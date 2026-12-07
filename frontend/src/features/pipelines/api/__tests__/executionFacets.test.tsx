/**
 * `useExecutionFacets` — the filter-option source for the Executions Hub.
 *
 * Exercised against a real `QueryClient` rather than a mocked hook, because the two
 * properties worth protecting here are both properties of the QUERY: that it fires on
 * mount without being asked, and that its key is derived from the filters alone. A
 * component test with the hook mocked cannot see either — it would pass just as well
 * against a version that never fetched at all.
 */

import { describe, it, expect, vi, beforeEach } from 'vitest';
import { createElement, type ReactNode } from 'react';
import { renderHook, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';

vi.mock('@/shared/api/apiClient', () => ({
  api: { get: vi.fn(), post: vi.fn(), patch: vi.fn(), delete: vi.fn() },
}));

vi.mock('@/utils/logger', () => ({
  logger: { debug: vi.fn(), info: vi.fn(), warn: vi.fn(), error: vi.fn() },
}));

import { api } from '@/shared/api/apiClient';
import {
  useExecutionFacets,
  executionKeys,
  executionFacetKeys,
  type ExecutionFacetFilters,
} from '../executions';

const RESPONSE = {
  data: {
    facets: [
      { axis: 'status', values: [{ value: 'failed', count: 6 }], truncated: false },
      {
        axis: 'pipeline_id',
        values: [{ value: 'p1', count: 3, label: 'Ingest video' }],
        truncated: true,
      },
      { axis: 'trigger_source', values: [], truncated: false },
      { axis: 'environment', values: [], truncated: false },
    ],
  },
};

/** A wrapper plus the client behind it, so a test can invalidate deliberately. */
function makeHarness() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  const wrapper = ({ children }: { children: ReactNode }) =>
    createElement(QueryClientProvider, { client }, children);
  return { client, wrapper };
}

function renderFacets(filters: ExecutionFacetFilters = {}) {
  const { client, wrapper } = makeHarness();
  return { client, ...renderHook(() => useExecutionFacets(filters), { wrapper }) };
}

/** The path a call was made with, or undefined if nothing was requested. */
const requestedPath = () => vi.mocked(api.get).mock.calls[0]?.[0] as string | undefined;

describe('useExecutionFacets', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(api.get).mockResolvedValue(RESPONSE);
  });

  it('fetches as soon as it is mounted, with nobody asking it to', async () => {
    // THE eager-load contract. The Hub mounts this on page visit so the filter panel is
    // already populated the first time it is opened — a panel that starts empty is
    // indistinguishable from an axis with genuinely no values, and that is the one
    // moment the user is looking straight at it.
    renderFacets();

    await waitFor(() => expect(api.get).toHaveBeenCalledTimes(1));
  });

  it('does not wait for a filter to be applied before asking', async () => {
    // The unfiltered case is the one that matters: it is what a page visit looks like.
    renderFacets({});

    await waitFor(() => expect(requestedPath()).toBe('pipelines/executions/facets'));
  });

  it('requests a path with no leading slash', async () => {
    renderFacets();
    await waitFor(() => expect(api.get).toHaveBeenCalled());

    // Repo rule: `api.get('teams/123')`, never '/teams/123'.
    expect(requestedPath()!.startsWith('/')).toBe(false);
  });

  it('can be gated off, for a caller with no filter UI mounted', async () => {
    // The escape hatch exists, but the Hub deliberately does not use it — see the hook's
    // doc comment. Pinned so "enabled" is known to work if a future surface needs it.
    const { wrapper } = makeHarness();
    renderHook(() => useExecutionFacets({}, false), { wrapper });

    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(api.get).not.toHaveBeenCalled();
  });

  it('is not swept up when the executions LIST is invalidated', async () => {
    // Regression. React Query invalidates by key PREFIX, and
    // `useExecutionWebSocket` invalidates `executionKeys.lists()` on EVERY inbound
    // message on the tenant-wide channel — as do the retry/abort/batch-retry mutations.
    // While this query lived under `lists()` it was swept up by all of them: a fresh
    // four-aggregation request per execution status transition, and option lists
    // re-counting underneath an open popover. That silently undid both the 60s
    // staleTime and the deliberate no-polling decision.
    const { client } = renderFacets();
    await waitFor(() => expect(api.get).toHaveBeenCalledTimes(1));

    await client.invalidateQueries({ queryKey: executionKeys.lists() });
    await new Promise((resolve) => setTimeout(resolve, 20));

    expect(api.get).toHaveBeenCalledTimes(1);
  });

  it('is still invalidatable on purpose, through its own namespace', async () => {
    // The flip side of the isolation above: a caller that genuinely needs fresh counts
    // must have a way to ask, or the only lever left would be waiting out staleTime.
    const { client } = renderFacets();
    await waitFor(() => expect(api.get).toHaveBeenCalledTimes(1));

    await client.invalidateQueries({ queryKey: executionFacetKeys.all() });

    await waitFor(() => expect(api.get).toHaveBeenCalledTimes(2));
  });

  it('keys the request on the filters, sorted so one state is one cache entry', async () => {
    renderFacets({ status: 'failed', pipeline_id: 'p1,p2', q: 'boom' });
    await waitFor(() => expect(api.get).toHaveBeenCalled());

    // Sorted alphabetically, so two objects describing the same filter state produce one
    // entry rather than one per key insertion order.
    expect(requestedPath()).toBe(
      'pipelines/executions/facets?pipeline_id=p1%2Cp2&q=boom&status=failed'
    );
  });

  it('omits an unset filter rather than sending it empty', async () => {
    renderFacets({ status: '', q: undefined, include_test: false });
    await waitFor(() => expect(api.get).toHaveBeenCalled());

    // `include_test: false` is the server default and an empty status means "all", so
    // sending either would split the cache for a filter state identical to unfiltered.
    expect(requestedPath()).toBe('pipelines/executions/facets');
  });

  it('sends include_test when it is actually on', async () => {
    renderFacets({ include_test: true });
    await waitFor(() => expect(api.get).toHaveBeenCalled());

    expect(requestedPath()).toBe('pipelines/executions/facets?include_test=true');
  });

  it('hands back facets keyed by axis, so a caller reads one directly', async () => {
    const { result } = renderFacets();

    await waitFor(() => expect(result.current.data).toBeDefined());
    // Keyed client-side; the WIRE carries the axis as a field, because the response
    // boundary camelCases dict keys and would rename `trigger_source`.
    expect(Object.keys(result.current.data!).sort()).toEqual([
      'environment',
      'pipeline_id',
      'status',
      'trigger_source',
    ]);
    expect(result.current.data!.pipeline_id!.values[0]).toEqual({
      value: 'p1',
      count: 3,
      label: 'Ingest video',
    });
    expect(result.current.data!.pipeline_id!.truncated).toBe(true);
  });

  it('retries once, then leaves the axes undefined when search is down', async () => {
    // A 503 must not fail the page: the list has its own degraded banner and the filter
    // simply has nothing to offer.
    vi.mocked(api.get).mockRejectedValue(new Error('SEARCH_UNAVAILABLE'));
    const { result } = renderFacets();

    // The hook pins `retry: 1`, which overrides the client default here, so the error
    // only surfaces after one retry and its backoff — hence the raised timeout. One
    // retry covers a transient blip; hammering a degraded search service to fill in
    // option counts helps nobody.
    await waitFor(() => expect(result.current.isError).toBe(true), { timeout: 5000 });
    expect(api.get).toHaveBeenCalledTimes(2);
    expect(result.current.data).toBeUndefined();
  });
});
