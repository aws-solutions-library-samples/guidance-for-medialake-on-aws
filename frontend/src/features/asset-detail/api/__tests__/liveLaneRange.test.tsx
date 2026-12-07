/**
 * A live or stalled source's lanes are read by range (
 * the server answers `400 RANGE_REQUIRED` to a whole-lane read). Until the viewport read,
 * every lane surface reads the tail of the timeline; a file and a completed
 * source still read whole.
 */
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { renderHook, waitFor } from '@testing-library/react';
import type { ReactNode } from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const apiGet = vi.fn();
vi.mock('@/shared/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/api')>();
  return {
    ...actual,
    api: { ...actual.api, get: (...args: unknown[]) => apiGet(...args) },
  };
});

const assetRead = vi.fn();
vi.mock('../queries', () => ({ useAsset: () => assetRead() }));

import { useNamespaceSegments } from '../segments';
import { LIVE_TAIL_AHEAD_MS, LIVE_TAIL_BACK_MS, liveTailRange } from '../../utils/liveSource';

const START_NS = 1_761_200_040_000_000_000n;
const MINUTE_NS = 60_000_000_000n;

function timeline(minutes: number, liveness: 'live' | 'stalled' | 'complete' = 'live') {
  return {
    start: START_NS.toString(),
    head: (START_NS + BigInt(minutes) * MINUTE_NS).toString(),
    end: liveness === 'complete' ? (START_NS + BigInt(minutes) * MINUTE_NS).toString() : null,
    liveness,
  };
}

function wrapper() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  );
}

function lanePage() {
  return {
    data: {
      segments: {
        namespace: 'audio.transcript',
        alias: 'production',
        version: 3,
        items: [],
        pagination: { nextCursor: null, hasMore: false, pageSize: 500 },
      },
    },
  };
}

beforeEach(() => {
  apiGet.mockReset();
  assetRead.mockReset();
  apiGet.mockResolvedValue(lanePage());
});

describe('liveTailRange', () => {
  it('reads the tail of an open source, quantised to the minute', () => {
    expect(liveTailRange(timeline(47))).toEqual({
      fromMs: 47 * 60_000 - LIVE_TAIL_BACK_MS,
      toMs: 47 * 60_000 + LIVE_TAIL_AHEAD_MS,
    });
  });

  it('never starts before the timeline', () => {
    expect(liveTailRange(timeline(3))).toEqual({
      fromMs: 0,
      toMs: 3 * 60_000 + LIVE_TAIL_AHEAD_MS,
    });
  });

  it('a stalled source is still read by range; a completed one and a file are not', () => {
    expect(liveTailRange(timeline(10, 'stalled'))).not.toBeNull();
    expect(liveTailRange(timeline(10, 'complete'))).toBeNull();
    expect(liveTailRange(null)).toBeNull();
  });
});

describe('useNamespaceSegments on a live source', () => {
  it('sends the tail range and keys the cache by it', async () => {
    assetRead.mockReturnValue({ data: { assetId: 'a2', mediaTimeline: timeline(47) } });
    const { result } = renderHook(
      () => useNamespaceSegments('a2', 'audio.transcript', 'production'),
      { wrapper: wrapper() }
    );
    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    const url = String(apiGet.mock.calls[0][0]);
    const params = new URLSearchParams(url.split('?')[1]);
    expect(params.get('fromMs')).toBe(String(47 * 60_000 - LIVE_TAIL_BACK_MS));
    expect(params.get('toMs')).toBe(String(47 * 60_000 + LIVE_TAIL_AHEAD_MS));
  });

  it('reads a file-backed asset whole, as before', async () => {
    assetRead.mockReturnValue({ data: { assetId: 'a1' } });
    const { result } = renderHook(
      () => useNamespaceSegments('a1', 'audio.transcript', 'production'),
      { wrapper: wrapper() }
    );
    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    const params = new URLSearchParams(String(apiGet.mock.calls[0][0]).split('?')[1]);
    expect(params.has('fromMs')).toBe(false);
  });

  it('waits for the asset read before the first lane request', () => {
    assetRead.mockReturnValue({ data: undefined });
    renderHook(() => useNamespaceSegments('a2', 'audio.transcript', 'production'), {
      wrapper: wrapper(),
    });
    expect(apiGet).not.toHaveBeenCalled();
  });
});
