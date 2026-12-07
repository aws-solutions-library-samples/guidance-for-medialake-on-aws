/**
 * The client half of search telemetry.
 *
 * The acceptance is a client-side criterion — only the client knows what was actually put
 * on screen, in what order, and what was clicked. Three properties carry this file, and each one
 * fails *silently* if wrong, which is why they are asserted rather than assumed:
 *
 * 1. **Once per search, not per render or per page.** A duplicate impression double-counts every
 *    row in every downstream metric.
 * 2. **Positions are cumulative across pages.** A click on the first row of page 3 recorded as
 *    position 0 invalidates every position-based metric with nothing about the data looking
 *    wrong.
 * 3. **Only once settled.** An impression emitted mid-fetch reports `matchedDocuments: 0` for a
 *    search that found thousands — poisoning exactly the zero-result signal this stream exists
 *    to produce.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { renderHook } from '@testing-library/react';

const recordImpression = vi.fn();
const recordClick = vi.fn();
let uuidCounter = 0;
vi.mock('../api/telemetry', () => ({
  recordImpression: (...args: unknown[]) => recordImpression(...args),
  recordClick: (...args: unknown[]) => recordClick(...args),
  newImpressionId: () => `imp-${++uuidCounter}`,
  searchSessionId: () => 'sess-fixed',
}));

import { useSearchTelemetry } from '../hooks/useSearchTelemetry';
import type { ContentSearchItem, SearchFilters, SearchSort } from '../types';

const SORT: SearchSort = { field: 'relevance', order: 'desc' };
const FILTERS: SearchFilters = { query: 'sunset', facetValues: {}, facetRanges: {} };

function rows(n: number, offset = 0): ContentSearchItem[] {
  return Array.from(
    { length: n },
    (_, i) => ({ docId: `d${i + offset}`, documentKind: 'asset' }) as ContentSearchItem
  );
}

function args(over: Partial<Parameters<typeof useSearchTelemetry>[0]> = {}) {
  return {
    query: 'sunset',
    filters: FILTERS,
    sort: SORT,
    profileId: 'sp-1',
    results: rows(3),
    matchedDocuments: 42,
    searchPlan: { searchMode: 'keyword' },
    isLoading: false,
    isFetching: false,
    hasError: false,
    ...over,
  };
}

beforeEach(() => {
  recordImpression.mockClear();
  recordClick.mockClear();
  uuidCounter = 0;
});
afterEach(() => vi.clearAllMocks());

describe('one impression per settled search', () => {
  it('emits once with the rows and their positions', () => {
    renderHook(() => useSearchTelemetry(args()));
    expect(recordImpression).toHaveBeenCalledOnce();
    expect(recordImpression.mock.calls[0][0]).toMatchObject({
      query: 'sunset',
      matchedDocuments: 42,
      rows: [
        { docId: 'd0', position: 0, documentKind: 'asset' },
        { docId: 'd1', position: 1, documentKind: 'asset' },
        { docId: 'd2', position: 2, documentKind: 'asset' },
      ],
    });
  });

  it('does not emit again on a re-render', () => {
    const { rerender } = renderHook(
      (props: Parameters<typeof useSearchTelemetry>[0]) => useSearchTelemetry(props),
      { initialProps: args() }
    );
    rerender(args());
    rerender(args());
    expect(recordImpression).toHaveBeenCalledOnce();
  });

  it('does NOT emit again when a further page arrives', () => {
    // Paging deeper into the same search is the same search. Emitting again would double-count
    // every row already recorded.
    const { rerender } = renderHook(
      (props: Parameters<typeof useSearchTelemetry>[0]) => useSearchTelemetry(props),
      { initialProps: args({ results: rows(3) }) }
    );
    rerender(args({ results: rows(6) }));
    expect(recordImpression).toHaveBeenCalledOnce();
    expect(recordImpression.mock.calls[0][0].rows).toHaveLength(3);
  });

  it('emits again for a genuinely different search', () => {
    const { rerender } = renderHook(
      (props: Parameters<typeof useSearchTelemetry>[0]) => useSearchTelemetry(props),
      { initialProps: args() }
    );
    rerender(args({ query: 'concert', filters: { ...FILTERS, query: 'concert' } }));
    expect(recordImpression).toHaveBeenCalledTimes(2);
  });

  it.each([
    ['a facet selection', { filters: { ...FILTERS, facetValues: { tags: ['live'] } } }],
    ['a range', { filters: { ...FILTERS, facetRanges: { dur: { min: '1' } } } }],
    ['the semantic flag', { filters: { ...FILTERS, semantic: true } }],
    ['the sort', { sort: { field: 'createdAt', order: 'desc' } as SearchSort }],
    ['the profile', { profileId: 'sp-2' }],
  ])('treats a change of %s as a new search', (_label, over) => {
    const { rerender } = renderHook(
      (props: Parameters<typeof useSearchTelemetry>[0]) => useSearchTelemetry(props),
      { initialProps: args() }
    );
    rerender(args(over as never));
    expect(recordImpression).toHaveBeenCalledTimes(2);
  });
});

describe('only once the search has settled', () => {
  it('waits while loading', () => {
    renderHook(() => useSearchTelemetry(args({ isLoading: true })));
    expect(recordImpression).not.toHaveBeenCalled();
  });

  it('waits while fetching', () => {
    // An impression emitted mid-fetch reports matchedDocuments: 0 for a search that found
    // thousands, which poisons the zero-result signal.
    renderHook(() => useSearchTelemetry(args({ isFetching: true })));
    expect(recordImpression).not.toHaveBeenCalled();
  });

  it('never records an errored search — a failed request is not an impression of anything', () => {
    renderHook(() => useSearchTelemetry(args({ hasError: true })));
    expect(recordImpression).not.toHaveBeenCalled();
  });

  it('emits once the fetch completes', () => {
    const { rerender } = renderHook(
      (props: Parameters<typeof useSearchTelemetry>[0]) => useSearchTelemetry(props),
      { initialProps: args({ isLoading: true }) }
    );
    expect(recordImpression).not.toHaveBeenCalled();
    rerender(args({ isLoading: false }));
    expect(recordImpression).toHaveBeenCalledOnce();
  });
});

describe('a zero-result search IS recorded', () => {
  it('emits with an empty row list', () => {
    // The single most useful signal in this stream.
    renderHook(() => useSearchTelemetry(args({ results: [], matchedDocuments: 0 })));
    expect(recordImpression).toHaveBeenCalledOnce();
    expect(recordImpression.mock.calls[0][0]).toMatchObject({ rows: [], matchedDocuments: 0 });
  });
});

describe('rows that cannot be joined are dropped', () => {
  it('omits a row with no document id', () => {
    const mixed = [
      { docId: 'd0', documentKind: 'asset' },
      { documentKind: 'asset' },
      { docId: 'd2', documentKind: 'segment' },
    ] as ContentSearchItem[];
    renderHook(() => useSearchTelemetry(args({ results: mixed })));
    // Positions follow the RENDERED order, so the surviving rows keep their real indices.
    expect(recordImpression.mock.calls[0][0].rows).toEqual([
      { docId: 'd0', position: 0, documentKind: 'asset' },
      { docId: 'd2', position: 2, documentKind: 'segment' },
    ]);
  });
});

describe('clicks join their impression', () => {
  it('carries the impression id', () => {
    const { result } = renderHook(() => useSearchTelemetry(args()));
    result.current.onResultClick('d1', 1, 'asset');
    expect(recordClick).toHaveBeenCalledWith(
      expect.objectContaining({
        impressionId: recordImpression.mock.calls[0][0].impressionId,
        docId: 'd1',
        position: 1,
        documentKind: 'asset',
      })
    );
  });

  it('is attributed to the CURRENT impression after a new search', () => {
    const { result, rerender } = renderHook(
      (props: Parameters<typeof useSearchTelemetry>[0]) => useSearchTelemetry(props),
      { initialProps: args() }
    );
    rerender(args({ query: 'concert', filters: { ...FILTERS, query: 'concert' } }));
    result.current.onResultClick('d0', 0);
    const second = recordImpression.mock.calls[1][0].impressionId;
    expect(recordClick.mock.calls[0][0].impressionId).toBe(second);
    expect(second).not.toBe(recordImpression.mock.calls[0][0].impressionId);
  });

  it('ignores a click with no document id rather than emitting a useless event', () => {
    const { result } = renderHook(() => useSearchTelemetry(args()));
    result.current.onResultClick('', 0);
    expect(recordClick).not.toHaveBeenCalled();
  });

  it('records position 0 — the top result, and the most important one', () => {
    const { result } = renderHook(() => useSearchTelemetry(args()));
    result.current.onResultClick('d0', 0);
    expect(recordClick.mock.calls[0][0].position).toBe(0);
  });
});

describe('the reformulation chain', () => {
  it('starts at sequence 0 with no previous query', () => {
    // The first search is the baseline every reformulation is measured against, so it has to be
    // distinguishable from "the second search, whose predecessor we lost".
    renderHook(() => useSearchTelemetry(args()));
    expect(recordImpression).toHaveBeenCalledWith(
      expect.objectContaining({
        searchSessionId: 'sess-fixed',
        querySequence: 0,
        previousQuery: undefined,
      })
    );
  });

  it('advances the sequence and carries the query it followed', () => {
    const { rerender } = renderHook((props: { query: string }) => useSearchTelemetry(args(props)), {
      initialProps: { query: 'sunset' },
    });
    rerender({ query: 'sunset over bay' });

    expect(recordImpression).toHaveBeenCalledTimes(2);
    expect(recordImpression.mock.calls[1][0]).toMatchObject({
      query: 'sunset over bay',
      querySequence: 1,
      previousQuery: 'sunset',
      searchSessionId: 'sess-fixed',
    });
  });

  it('does not consume a sequence number for a search that never emitted', () => {
    // A gap would read as a reformulation nobody made. The sequence tracks EMITTED impressions,
    // not attempted searches.
    const { rerender } = renderHook(
      (props: { query: string; hasError?: boolean }) => useSearchTelemetry(args(props)),
      { initialProps: { query: 'sunset' } as { query: string; hasError?: boolean } }
    );
    rerender({ query: 'concert', hasError: true });
    rerender({ query: 'crowd' });

    expect(recordImpression).toHaveBeenCalledTimes(2);
    expect(recordImpression.mock.calls[1][0]).toMatchObject({
      query: 'crowd',
      querySequence: 1,
      // The errored search is not the predecessor either — nothing was shown for it.
      previousQuery: 'sunset',
    });
  });

  it('records a filter-only change as the same words, which is what it is', () => {
    // `previousQuery === query` is the honest record of "same query, different filters", and is
    // distinguishable from a rephrase by exactly that equality.
    const { rerender } = renderHook(
      (props: { filters: SearchFilters }) => useSearchTelemetry(args(props)),
      { initialProps: { filters: FILTERS } }
    );
    rerender({ filters: { ...FILTERS, facetValues: { 'fld-x': ['mp4'] } } });

    expect(recordImpression).toHaveBeenCalledTimes(2);
    expect(recordImpression.mock.calls[1][0]).toMatchObject({
      query: 'sunset',
      previousQuery: 'sunset',
      querySequence: 1,
    });
  });

  it('does not advance the sequence when paging the same search', () => {
    // Paging is not a reformulation. This is the same guard as "one impression per search",
    // restated for the chain because a per-page increment would inflate every chain length.
    const { rerender } = renderHook(
      (props: { results: ContentSearchItem[] }) => useSearchTelemetry(args(props)),
      { initialProps: { results: rows(2) } }
    );
    rerender({ results: rows(4) });

    expect(recordImpression).toHaveBeenCalledTimes(1);
  });

  it('leaves an empty query out rather than recording it as a blank predecessor', () => {
    const { rerender } = renderHook((props: { query: string }) => useSearchTelemetry(args(props)), {
      initialProps: { query: '   ' },
    });
    rerender({ query: 'sunset' });

    expect(recordImpression.mock.calls[1][0]).toMatchObject({ previousQuery: undefined });
  });
});

describe('scope telemetry', () => {
  const scope = {
    scope: 'assets' as const,
    scopeSource: 'profile' as const,
    transitionOrigin: 'new' as const,
    railRowsRemoved: 0,
  };

  it('attaches what the page searched and how it was reached', () => {
    renderHook(() => useSearchTelemetry(args({ scope })));
    expect(recordImpression.mock.calls[0][0]).toMatchObject(scope);
  });

  it('records a new impression when only the scope changes', () => {
    const { rerender } = renderHook((a) => useSearchTelemetry(a), {
      initialProps: args({ scope }),
    });
    rerender(args({ scope: { ...scope, scope: 'all', scopeSource: 'url' } }));
    expect(recordImpression).toHaveBeenCalledTimes(2);
    expect(recordImpression.mock.calls[1][0]).toMatchObject({ scope: 'all', scopeSource: 'url' });
  });
});
