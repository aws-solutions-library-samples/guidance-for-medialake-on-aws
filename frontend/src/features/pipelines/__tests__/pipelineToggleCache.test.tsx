/**
 * Pipeline enable/disable — list cache must not be overwritten by a stale projection.
 *
 * Regression guard for a post-deployment defect: the toggle succeeded (HTTP 200,
 * event-source mapping updated, DynamoDB persisted) but the row's `active` value
 * and the button label snapped back to the pre-toggle state and stayed there
 * until a full page reload.
 *
 * Cause: the pipelines LIST is served from the search projection, which the
 * indexer updates asynchronously. `onSuccess` invalidated the list immediately,
 * so the refetch raced the projection and re-read the OLD `active` value. On a
 * control that gates ingest that reads as "the action failed" and invites a
 * duplicate click.
 *
 * Contract asserted here:
 *   1. the authoritative `active` from the response is written into the cached row
 *      straight away, and
 *   2. the list is NOT invalidated immediately — the reconcile is deferred past
 *      the projection SLA.
 *
 * Each test is written so it FAILS against the previous implementation
 * (immediate `invalidateQueries` with no cache write).
 */
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { renderHook, act } from '@testing-library/react';
import type { ReactNode } from 'react';
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';

const postMock = vi.hoisted(() => vi.fn());
vi.mock('@/shared/api', async (orig) => {
  const actual = (await orig()) as Record<string, unknown>;
  return { ...actual, api: { post: postMock, get: vi.fn() } };
});

import { pipelineKeys, useDisablePipeline, useEnablePipeline } from '../api';
import { DEFAULT_RECONCILE_DELAY_MS } from '@/shared/api';

const PIPELINE_ID = 'e57b30c4-bcb7-4699-bd6d-2974f70306ab';

function seededClient(active: boolean): QueryClient {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  // Single-page ApiListResponse shape, as the list query caches it.
  client.setQueryData(pipelineKeys.list({}), {
    data: {
      items: [{ pipelineId: PIPELINE_ID, name: 'Default-Video-Pipeline', active }],
      pagination: {},
    },
  });
  return client;
}

function cachedActive(client: QueryClient): boolean | undefined {
  const cached = client.getQueryData(pipelineKeys.list({})) as
    | { data?: { items?: Array<{ pipelineId: string; active?: boolean }> } }
    | undefined;
  return cached?.data?.items?.find((p) => p.pipelineId === PIPELINE_ID)?.active;
}

function wrapper(client: QueryClient) {
  return ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  );
}

/** Count invalidations issued against the pipelines LIST key. */
function listInvalidationCount(spy: { mock: { calls: unknown[][] } }): number {
  const listsKey = JSON.stringify(pipelineKeys.lists());
  return spy.mock.calls.filter(
    (call) => JSON.stringify((call[0] as { queryKey?: unknown })?.queryKey) === listsKey
  ).length;
}

describe('pipeline enable/disable list cache', () => {
  beforeEach(() => {
    postMock.mockReset();
    vi.useFakeTimers();
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it('writes the disabled state into the cached row as soon as the call resolves', async () => {
    postMock.mockResolvedValue({ data: { active: false } });
    const client = seededClient(true);
    expect(cachedActive(client)).toBe(true);

    const { result } = renderHook(() => useDisablePipeline(), { wrapper: wrapper(client) });
    await act(async () => {
      await result.current.mutateAsync(PIPELINE_ID);
    });

    expect(cachedActive(client)).toBe(false);
  });

  it('writes the enabled state into the cached row as soon as the call resolves', async () => {
    postMock.mockResolvedValue({ data: { active: true } });
    const client = seededClient(false);

    const { result } = renderHook(() => useEnablePipeline(), { wrapper: wrapper(client) });
    await act(async () => {
      await result.current.mutateAsync(PIPELINE_ID);
    });

    expect(cachedActive(client)).toBe(true);
  });

  it('does not invalidate the list immediately, then reconciles after the projection SLA', async () => {
    postMock.mockResolvedValue({ data: { active: false } });
    const client = seededClient(true);
    const invalidate = vi.spyOn(client, 'invalidateQueries');

    const { result } = renderHook(() => useDisablePipeline(), { wrapper: wrapper(client) });
    await act(async () => {
      await result.current.mutateAsync(PIPELINE_ID);
    });

    // The immediate invalidate is exactly what raced the projection.
    expect(listInvalidationCount(invalidate)).toBe(0);
    expect(cachedActive(client)).toBe(false);

    await act(async () => {
      await vi.advanceTimersByTimeAsync(DEFAULT_RECONCILE_DELAY_MS + 50);
    });

    expect(listInvalidationCount(invalidate)).toBeGreaterThan(0);
  });

  it('falls back to the requested state when the response omits active', async () => {
    postMock.mockResolvedValue({ data: {} });
    const client = seededClient(true);

    const { result } = renderHook(() => useDisablePipeline(), { wrapper: wrapper(client) });
    await act(async () => {
      await result.current.mutateAsync(PIPELINE_ID);
    });

    expect(cachedActive(client)).toBe(false);
  });
});
