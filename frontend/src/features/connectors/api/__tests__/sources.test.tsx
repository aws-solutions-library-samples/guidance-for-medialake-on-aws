/**
 * The sources hooks against the design's contract (mocked API):
 * `GET/PUT/DELETE connectors/{id}/sources[/{ref}]` and
 * `GET connectors/{id}/sources/available?q&cursor&limit`.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, renderHook, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { ReactNode } from 'react';

const get = vi.fn();
const put = vi.fn();
const del = vi.fn();
vi.mock('@/shared/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/api')>();
  return {
    ...actual,
    api: {
      ...actual.api,
      get: (...args: unknown[]) => get(...args),
      put: (...args: unknown[]) => put(...args),
      delete: (...args: unknown[]) => del(...args),
    },
  };
});

import {
  connectorSourceKeys,
  isSourceGrowing,
  SOURCES_POLL_MS,
  useAvailableSources,
  useConnectorSources,
  useUnwatchSource,
  useWatchSource,
} from '../sources';
import type { ConnectorSource } from '../../types';

const SRC_A = '5f1b7a3c-1111-4b2a-9c3d-aaaaaaaaaaaa';
const SRC_B = '5f1b7a3c-2222-4b2a-9c3d-bbbbbbbbbbbb';

function makeClient() {
  return new QueryClient({ defaultOptions: { queries: { retry: false } } });
}

function wrapperFor(client: QueryClient) {
  return ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  );
}

const source = (over: Partial<ConnectorSource> = {}): ConnectorSource => ({
  sourceRef: SRC_A,
  label: 'Studio A',
  status: 'watching',
  assetId: 'asset-a',
  liveness: 'complete',
  head: '1761203600000000000',
  observedAt: '2026-10-23T10:00:00Z',
  error: null,
  ...over,
});

beforeEach(() => {
  get.mockReset();
  put.mockReset();
  del.mockReset();
});

afterEach(() => {
  vi.useRealTimers();
});

describe('isSourceGrowing', () => {
  it('is growing while live or stalled, or added and not yet observed', () => {
    expect(isSourceGrowing(source({ liveness: 'live' }))).toBe(true);
    expect(isSourceGrowing(source({ liveness: 'stalled' }))).toBe(true);
    expect(
      isSourceGrowing({ sourceRef: SRC_A, label: 'new', status: 'watching' } as ConnectorSource)
    ).toBe(true);
  });

  it('is not growing once complete, or when its observation failed', () => {
    expect(isSourceGrowing(source({ liveness: 'complete' }))).toBe(false);
    expect(
      isSourceGrowing({
        sourceRef: SRC_A,
        observedAt: '2026-10-23T10:00:00Z',
        error: { code: 'SOURCE_NOT_FOUND', message: 'gone' },
      })
    ).toBe(false);
  });
});

describe('useConnectorSources', () => {
  it('reads the watched sources of the connector', async () => {
    get.mockResolvedValue({ data: { items: [source()] } });
    const client = makeClient();
    const { result } = renderHook(() => useConnectorSources('conn-1'), {
      wrapper: wrapperFor(client),
    });

    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(get).toHaveBeenCalledWith('connectors/conn-1/sources');
    expect(result.current.data).toEqual([source()]);
  });

  it('reads nothing without a connector', () => {
    renderHook(() => useConnectorSources(undefined), { wrapper: wrapperFor(makeClient()) });
    expect(get).not.toHaveBeenCalled();
  });

  it('re-reads every 15 s while a source is live, and stops once all are complete', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    get
      .mockResolvedValueOnce({ data: { items: [source({ liveness: 'live' })] } })
      .mockResolvedValue({ data: { items: [source({ liveness: 'complete' })] } });
    const client = makeClient();
    const { result } = renderHook(() => useConnectorSources('conn-1'), {
      wrapper: wrapperFor(client),
    });
    await waitFor(() => expect(result.current.data?.[0]?.liveness).toBe('live'));
    expect(get).toHaveBeenCalledTimes(1);

    await act(async () => {
      await vi.advanceTimersByTimeAsync(SOURCES_POLL_MS);
    });
    await waitFor(() => expect(result.current.data?.[0]?.liveness).toBe('complete'));
    expect(get).toHaveBeenCalledTimes(2);

    // Every source is complete now: no further reads.
    await act(async () => {
      await vi.advanceTimersByTimeAsync(SOURCES_POLL_MS * 3);
    });
    expect(get).toHaveBeenCalledTimes(2);
  });

  it('does not poll when asked not to (the card)', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    get.mockResolvedValue({ data: { items: [source({ liveness: 'live' })] } });
    const { result } = renderHook(() => useConnectorSources('conn-1', { poll: false }), {
      wrapper: wrapperFor(makeClient()),
    });
    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(SOURCES_POLL_MS * 2);
    });
    expect(get).toHaveBeenCalledTimes(1);
  });
});

describe('useWatchSource', () => {
  it('PUTs the source with its label and refreshes the list', async () => {
    put.mockResolvedValue({ data: source({ sourceRef: SRC_B }) });
    const client = makeClient();
    client.setQueryData(connectorSourceKeys.list('conn-1'), [source()]);
    const { result } = renderHook(() => useWatchSource(), { wrapper: wrapperFor(client) });

    await act(async () => {
      await result.current.mutateAsync({
        connectorId: 'conn-1',
        sourceRef: SRC_B,
        label: 'Studio B',
      });
    });

    expect(put).toHaveBeenCalledWith(`connectors/conn-1/sources/${SRC_B}`, { label: 'Studio B' });
    expect(client.getQueryState(connectorSourceKeys.list('conn-1'))?.isInvalidated).toBe(true);
  });

  it('sends an empty body without a label', async () => {
    put.mockResolvedValue({ data: source() });
    const { result } = renderHook(() => useWatchSource(), { wrapper: wrapperFor(makeClient()) });
    await act(async () => {
      await result.current.mutateAsync({ connectorId: 'conn-1', sourceRef: SRC_A });
    });
    expect(put).toHaveBeenCalledWith(`connectors/conn-1/sources/${SRC_A}`, {});
  });
});

describe('useUnwatchSource', () => {
  it('DELETEs the source and drops it from the list at once', async () => {
    let resolveDelete: () => void = () => {};
    del.mockReturnValue(new Promise<void>((resolve) => (resolveDelete = resolve)));
    get.mockResolvedValue({ data: { items: [source({ sourceRef: SRC_B })] } });
    const client = makeClient();
    const key = connectorSourceKeys.list('conn-1');
    client.setQueryData(key, [source(), source({ sourceRef: SRC_B })]);
    const { result } = renderHook(() => useUnwatchSource(), { wrapper: wrapperFor(client) });

    act(() => {
      result.current.mutate({ connectorId: 'conn-1', sourceRef: SRC_A });
    });
    await waitFor(() =>
      expect(client.getQueryData<ConnectorSource[]>(key)?.map((s) => s.sourceRef)).toEqual([SRC_B])
    );
    expect(del).toHaveBeenCalledWith(`connectors/conn-1/sources/${SRC_A}`);
    resolveDelete();
    await waitFor(() => expect(result.current.isSuccess).toBe(true));
  });

  it('puts the source back when the server refuses', async () => {
    del.mockRejectedValue(new Error('boom'));
    const client = makeClient();
    const key = connectorSourceKeys.list('conn-1');
    client.setQueryData(key, [source()]);
    const { result } = renderHook(() => useUnwatchSource(), { wrapper: wrapperFor(client) });

    await act(async () => {
      await result.current.mutateAsync({ connectorId: 'conn-1', sourceRef: SRC_A }).catch(() => {});
    });
    expect(client.getQueryData<ConnectorSource[]>(key)?.map((s) => s.sourceRef)).toEqual([SRC_A]);
  });
});

describe('useAvailableSources', () => {
  it('sends q and limit, then pages with the cursor', async () => {
    get
      .mockResolvedValueOnce({
        data: { items: [{ sourceRef: SRC_A, label: 'Studio A' }], nextCursor: 'c2' },
      })
      .mockResolvedValueOnce({ data: { items: [{ sourceRef: SRC_B, label: 'Studio B' }] } });
    const { result } = renderHook(() => useAvailableSources('conn-1', ' studio '), {
      wrapper: wrapperFor(makeClient()),
    });

    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(get).toHaveBeenNthCalledWith(1, 'connectors/conn-1/sources/available?q=studio&limit=50');
    expect(result.current.hasNextPage).toBe(true);

    await act(async () => {
      await result.current.fetchNextPage();
    });
    expect(get).toHaveBeenNthCalledWith(
      2,
      'connectors/conn-1/sources/available?q=studio&cursor=c2&limit=50'
    );
    await waitFor(() =>
      expect(result.current.data?.pages.flatMap((p) => p.items).map((i) => i.sourceRef)).toEqual([
        SRC_A,
        SRC_B,
      ])
    );
    expect(result.current.hasNextPage).toBe(false);
  });

  it('omits q when the search is empty, and reads nothing while disabled', async () => {
    get.mockResolvedValue({ data: { items: [] } });
    const { rerender } = renderHook(
      ({ enabled }) => useAvailableSources('conn-1', '', { enabled }),
      { wrapper: wrapperFor(makeClient()), initialProps: { enabled: false } }
    );
    expect(get).not.toHaveBeenCalled();
    rerender({ enabled: true });
    await waitFor(() =>
      expect(get).toHaveBeenCalledWith('connectors/conn-1/sources/available?limit=50')
    );
  });
});
