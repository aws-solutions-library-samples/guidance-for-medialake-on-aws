/**
 * The setup and sync-mode hooks against the API contract (mocked client):
 * `GET connectors/{id}/setup`, `POST connectors/{id}/setup/check`,
 * `POST connectors/{id}/sync` with `mode`.
 */

import { beforeEach, describe, expect, it, vi } from 'vitest';
import { act, renderHook, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { ReactNode } from 'react';

const get = vi.fn();
const post = vi.fn();
const rawGet = vi.fn();
vi.mock('@/shared/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/api')>();
  return {
    ...actual,
    api: {
      ...actual.api,
      get: (...args: unknown[]) => get(...args),
      post: (...args: unknown[]) => post(...args),
      raw: () => ({ get: (...args: unknown[]) => rawGet(...args) }),
    },
  };
});

import { ApiError } from '@/shared/api';
import { logger } from '@/utils/logger';
import {
  connectorKeys,
  useCheckConnectorSetup,
  useConnectorSetup,
  useDownloadSetupTemplate,
  useMakeSetupSecret,
  useTriggerSync,
} from '..';

function apiError(status: number, code: string, message: string) {
  return new ApiError({
    status,
    error: { code, message, correlationId: 'c', timestamp: '2026-12-19T00:00:00Z' },
  });
}

function makeClient() {
  return new QueryClient({ defaultOptions: { queries: { retry: false } } });
}

function wrapperFor(client: QueryClient) {
  return ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  );
}

beforeEach(() => {
  get.mockReset();
  post.mockReset();
});

describe('useConnectorSetup', () => {
  it('reads the setup view without a leading slash', async () => {
    const view = { kind: 'git', values: [], secrets: [], outputs: [], template: {} };
    get.mockResolvedValue({ data: view });
    const { result } = renderHook(() => useConnectorSetup('c1'), {
      wrapper: wrapperFor(makeClient()),
    });
    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(get).toHaveBeenCalledWith('connectors/c1/setup');
    expect(result.current.data).toEqual(view);
  });

  it('does not ask for an empty id', () => {
    renderHook(() => useConnectorSetup(''), { wrapper: wrapperFor(makeClient()) });
    expect(get).not.toHaveBeenCalled();
  });

  it('keeps the refusal code of a 409', async () => {
    get.mockRejectedValue(apiError(409, 'SETUP_UNAVAILABLE', 'not ready'));
    const { result } = renderHook(() => useConnectorSetup('c1'), {
      wrapper: wrapperFor(makeClient()),
    });
    await waitFor(() => expect(result.current.isError).toBe(true));
    expect(result.current.error?.code).toBe('SETUP_UNAVAILABLE');
    // A 409 is an answer: it is asked once.
    expect(get).toHaveBeenCalledTimes(1);
  });
});

describe('useCheckConnectorSetup', () => {
  it('posts the check and refreshes the connector on a pass', async () => {
    post.mockResolvedValue({
      data: {
        passed: true,
        checks: [{ name: 'Sign-in', status: 'pass' }],
        status: 'active',
      },
    });
    const client = makeClient();
    const invalidate = vi.spyOn(client, 'invalidateQueries');
    const { result } = renderHook(() => useCheckConnectorSetup(), { wrapper: wrapperFor(client) });
    await act(async () => {
      await result.current.mutateAsync('c1');
    });
    expect(post).toHaveBeenCalledWith('connectors/c1/setup/check');
    const keys = invalidate.mock.calls.map((c) => (c[0] as { queryKey: unknown }).queryKey);
    expect(keys).toContainEqual(connectorKeys.detail('c1'));
    expect(keys).toContainEqual(connectorKeys.lists());
  });

  it('does not refresh the connector on a failed check', async () => {
    post.mockResolvedValue({
      data: {
        passed: false,
        checks: [{ name: 'Read', status: 'fail', message: 'denied' }],
        status: 'awaiting_setup',
      },
    });
    const client = makeClient();
    const invalidate = vi.spyOn(client, 'invalidateQueries');
    const { result } = renderHook(() => useCheckConnectorSetup(), { wrapper: wrapperFor(client) });
    await act(async () => {
      await result.current.mutateAsync('c1');
    });
    expect(invalidate).not.toHaveBeenCalled();
  });

  it('keeps the code of a 502', async () => {
    post.mockRejectedValue(apiError(502, 'SETUP_CHECK_WORKER_ERROR', 'x'));
    const { result } = renderHook(() => useCheckConnectorSetup(), {
      wrapper: wrapperFor(makeClient()),
    });
    await act(async () => {
      await result.current.mutateAsync('c1').catch(() => undefined);
    });
    await waitFor(() => expect(result.current.isError).toBe(true));
    expect(result.current.error?.code).toBe('SETUP_CHECK_WORKER_ERROR');
  });
});

describe('useDownloadSetupTemplate', () => {
  // The body IS the template: a JSON document, no envelope. A made-up one.
  const TEMPLATE =
    '{"$schema":"https://example.test/schema#","parameters":{"x":{}},"marker":"T-1"}';
  let saved: Array<{ download: string; href: string }>;
  let blobs: Blob[];

  beforeEach(() => {
    rawGet.mockReset();
    saved = [];
    blobs = [];
    Object.defineProperty(URL, 'createObjectURL', {
      configurable: true,
      value: vi.fn((blob: Blob) => {
        blobs.push(blob);
        return 'blob:made-up';
      }),
    });
    Object.defineProperty(URL, 'revokeObjectURL', { configurable: true, value: vi.fn() });
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function (
      this: HTMLAnchorElement
    ) {
      saved.push({ download: this.download, href: this.href });
    });
  });

  const answer = (body: string, headers: Record<string, string> = {}) =>
    rawGet.mockResolvedValue(new Response(body, { status: 200, headers }));

  async function download(client = makeClient()) {
    const { result } = renderHook(() => useDownloadSetupTemplate(), {
      wrapper: wrapperFor(client),
    });
    await act(async () => {
      await result.current.mutateAsync('c1').catch(() => undefined);
    });
    return { result, client };
  }

  it('reads the route without a leading slash, uncached, and saves under the served name', async () => {
    answer(TEMPLATE, {
      'Content-Type': 'application/json',
      'Content-Disposition': 'attachment; filename="medialake-made-up-1a2b3c4d.json"',
    });
    const { result } = await download();

    expect(rawGet).toHaveBeenCalledWith(
      'connectors/c1/setup/template',
      expect.objectContaining({ cache: 'no-store', suppressGlobalError: true })
    );
    expect(saved).toEqual([{ download: 'medialake-made-up-1a2b3c4d.json', href: 'blob:made-up' }]);
    // Saved as served: the raw body, not unwrapped, not re-serialised.
    // jsdom's Blob has no text(); FileReader reads it.
    const text = await new Promise<string>((resolve) => {
      const reader = new FileReader();
      reader.onload = () => resolve(String(reader.result));
      reader.readAsText(blobs[0]);
    });
    expect(text).toBe(TEMPLATE);
    expect(blobs[0].type).toBe('application/json');
    expect(result.current.data).toEqual({ filename: 'medialake-made-up-1a2b3c4d.json' });
  });

  it('falls back to medialake-setup.json when the answer names no file', async () => {
    answer(TEMPLATE, { 'Content-Type': 'application/json' });
    await download();
    expect(saved[0].download).toBe('medialake-setup.json');
  });

  it('never keeps the body in a cache and never logs it', async () => {
    const spies = (['debug', 'info', 'warn', 'error'] as const).map((level) =>
      vi.spyOn(logger, level)
    );
    answer(TEMPLATE, { 'Content-Disposition': 'attachment; filename="t.json"' });
    const { client } = await download();

    expect(client.getQueryCache().getAll()).toHaveLength(0);
    const kept = JSON.stringify(
      client
        .getMutationCache()
        .getAll()
        .map((m) => m.state.data)
    );
    expect(kept).not.toContain('T-1');
    for (const spy of spies) {
      expect(JSON.stringify(spy.mock.calls)).not.toContain('T-1');
    }
  });

  it('keeps the code and message of a 409 SETUP_UNAVAILABLE and saves nothing', async () => {
    rawGet.mockRejectedValue(apiError(409, 'SETUP_UNAVAILABLE', 'no issuer address yet'));
    const { result } = await download();

    await waitFor(() => expect(result.current.isError).toBe(true));
    expect(result.current.error?.code).toBe('SETUP_UNAVAILABLE');
    expect(result.current.error?.message).toBe('no issuer address yet');
    expect(saved).toEqual([]);
  });

  it('refuses an answer that is not a JSON document, and saves nothing', async () => {
    answer('<html>not the template</html>', { 'Content-Type': 'text/html' });
    const { result } = await download();

    await waitFor(() => expect(result.current.isError).toBe(true));
    expect(saved).toEqual([]);
  });
});

describe('useTriggerSync', () => {
  it('sends mode copy by default', async () => {
    post.mockResolvedValue({ data: { syncId: 's1' } });
    const { result } = renderHook(() => useTriggerSync(), { wrapper: wrapperFor(makeClient()) });
    await act(async () => {
      await result.current.mutateAsync({ connectorId: 'c1' });
    });
    expect(post).toHaveBeenCalledWith('connectors/c1/sync', { mode: 'copy' });
  });

  it('sends mode count when asked', async () => {
    post.mockResolvedValue({ data: { syncId: 's2', mode: 'count' } });
    const { result } = renderHook(() => useTriggerSync(), { wrapper: wrapperFor(makeClient()) });
    await act(async () => {
      await result.current.mutateAsync({ connectorId: 'c1', mode: 'count' });
    });
    expect(post).toHaveBeenCalledWith('connectors/c1/sync', { mode: 'count' });
  });
});

describe('useMakeSetupSecret', () => {
  const marker = `MARKER${'m'.repeat(58)}`;

  it('hands the key to onMade and keeps only the name in the mutation', async () => {
    post.mockResolvedValue({
      data: { name: 'eventKey', value: marker, previousValidUntil: '2026-12-20T06:12:00Z' },
    });
    const client = makeClient();
    const onMade = vi.fn();
    const { result } = renderHook(() => useMakeSetupSecret(), { wrapper: wrapperFor(client) });

    let answer: unknown;
    await act(async () => {
      answer = await result.current.mutateAsync({ connectorId: 'c1', name: 'eventKey', onMade });
    });

    expect(post).toHaveBeenCalledWith(
      'connectors/c1/setup/secret',
      { name: 'eventKey' },
      { cache: 'no-store', suppressGlobalError: true }
    );
    expect(onMade).toHaveBeenCalledWith({
      name: 'eventKey',
      value: marker,
      previousValidUntil: '2026-12-20T06:12:00Z',
    });
    expect(answer).toEqual({ name: 'eventKey' });
    await waitFor(() => expect(result.current.data).toEqual({ name: 'eventKey' }));
    const kept = client
      .getMutationCache()
      .getAll()
      .map((m) => JSON.stringify(m.state));
    expect(kept.join('')).not.toContain(marker);
  });

  it('logs a refusal by code and status only, and does not retry', async () => {
    const errorSpy = vi.spyOn(logger, 'error').mockImplementation(() => undefined);
    post.mockRejectedValue(apiError(503, 'SERVICE_UNAVAILABLE', 'down'));
    const client = new QueryClient({ defaultOptions: { mutations: { retry: 3 } } });
    const { result } = renderHook(() => useMakeSetupSecret(), { wrapper: wrapperFor(client) });

    await act(async () => {
      await result.current
        .mutateAsync({ connectorId: 'c1', name: 'eventKey', onMade: vi.fn() })
        .catch(() => undefined);
    });

    expect(post).toHaveBeenCalledTimes(1);
    expect(errorSpy).toHaveBeenCalledWith('[useMakeSetupSecret] Failed', {
      code: 'SERVICE_UNAVAILABLE',
      status: 503,
    });
    errorSpy.mockRestore();
  });

  it('a wrong-shape answer fails without calling onMade or naming the key', async () => {
    post.mockResolvedValue({ data: { name: 'otherKey', value: marker } });
    const onMade = vi.fn();
    const { result } = renderHook(() => useMakeSetupSecret(), {
      wrapper: wrapperFor(makeClient()),
    });

    let caught: unknown;
    await act(async () => {
      await result.current
        .mutateAsync({ connectorId: 'c1', name: 'eventKey', onMade })
        .catch((e: unknown) => {
          caught = e;
        });
    });

    expect(onMade).not.toHaveBeenCalled();
    expect(caught).toBeInstanceOf(ApiError);
    expect(JSON.stringify(caught) + String((caught as Error).message)).not.toContain(marker);
  });
});
