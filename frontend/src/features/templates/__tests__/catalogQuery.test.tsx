/**
 * The catalog listing hook — the surface must not blank between answers.
 *
 * Every facet tick, keystroke and sort change is a new query key. Without
 * `placeholderData: keepPreviousData` the hook has no data for the round trip, so
 * the grid, the facet rail (whose groups come from the response) and the count
 * line all vanish into a loading state and come back — which reads as the whole
 * page reloading, on a control you use repeatedly. Observed live: 400ms with no
 * grid and no rail after every checkbox.
 *
 * These tests drive the real hook against a stubbed transport, so they fail if the
 * option is removed rather than merely asserting it is present.
 */
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { renderHook, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const get = vi.fn();
vi.mock('@/shared/api', () => ({ api: { get: (...args: unknown[]) => get(...args) } }));
vi.mock('@/utils/logger', () => ({ logger: { warn: vi.fn(), error: vi.fn(), info: vi.fn() } }));

import { useCatalogList, toSearchParams } from '../api';
import type { CatalogQueryInput } from '../types';

function page(names: string[], facetValues: string[]) {
  return {
    data: {
      items: names.map((name) => ({ docType: 'resource', name, kind: [], tags: [] })),
      pagination: { nextCursor: null, hasMore: false },
    },
    meta: {
      summary: {
        facets: [{ axis: 'category', values: facetValues.map((v) => ({ value: v, count: 1 })) }],
        sort: 'name',
        degraded: false,
        total: names.length,
        unfilteredTotal: 9,
      },
    },
  };
}

function wrapper({ children }: { children: React.ReactNode }) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: Infinity } },
  });
  return <QueryClientProvider client={client}>{children}</QueryClientProvider>;
}

beforeEach(() => {
  get.mockReset();
});

describe('the listing holds its previous answer while the next one loads', () => {
  it('keeps rows, facets and totals through a query-key change', async () => {
    get.mockResolvedValueOnce(page(['Alpha', 'Beta'], ['review-suite', 'skills']));

    const { result, rerender } = renderHook(
      ({ query }: { query: CatalogQueryInput }) => useCatalogList(query),
      { wrapper, initialProps: { query: {} as CatalogQueryInput } }
    );

    await waitFor(() => expect(result.current.data).toBeDefined());
    expect(result.current.data?.pages[0].items).toHaveLength(2);

    // The next answer is deliberately slow, so the assertion below lands while it
    // is still in flight — exactly the window the user saw as a page reload.
    let release: (value: unknown) => void = () => {};
    get.mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          release = resolve;
        })
    );
    rerender({ query: { facets: { category: ['review-suite'] } } });

    await waitFor(() => expect(result.current.isFetching).toBe(true));
    // The surface still has something to render: rows, and the facet groups the
    // rail is built from. Blank here is the bug.
    expect(result.current.data?.pages[0].items).toHaveLength(2);
    expect(result.current.data?.pages[0].summary.facets[0].values).toHaveLength(2);
    expect(result.current.data?.pages[0].summary.total).toBe(2);
    // And it is NOT reported as a first load, which is what swaps the grid for a
    // loading state.
    expect(result.current.isLoading).toBe(false);

    release(page(['Alpha'], ['review-suite']));
    await waitFor(() => expect(result.current.data?.pages[0].items).toHaveLength(1));
  });

  it('still reports a genuine first load as loading', async () => {
    // The fix must not paper over the real empty state: with nothing cached there
    // is no previous answer to hold, and the grid should say so.
    get.mockImplementationOnce(() => new Promise(() => {}));
    const { result } = renderHook(() => useCatalogList({}), { wrapper });
    await waitFor(() => expect(result.current.isLoading).toBe(true));
    expect(result.current.data).toBeUndefined();
  });
});

describe('facet selections travel under their own axis name', () => {
  it('serializes each axis comma-separated, unrenamed (AR20)', () => {
    const params = toSearchParams({
      q: 'sports',
      sort: 'recent',
      facets: { category: ['review-suite'], kind: ['prompt', 'schema'] },
    });
    expect(params.get('category')).toBe('review-suite');
    expect(params.get('kind')).toBe('prompt,schema');
    expect(params.get('q')).toBe('sports');
    expect(params.get('sort')).toBe('recent');
  });
});
