/**
 * useSearchFeature — the request filters must follow the rail's `types`.
 *
 * Found live (test deployment, traced from the query cache) when the rail was scoped by a
 * `content.documentKind` facet pin: capabilities land and the route adds the rail's kinds
 * while the facet object `f` keeps its identity. A `filters` memo that ignored the late
 * input fired the asset query unscoped — entity documents allowed onto the asset rail —
 * and, when nothing else changed, that was the request the page kept. The pin became
 * `types`; the property is the same.
 */
import { renderHook } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { SearchFilters } from '../../types';

const contentSearchCalls: SearchFilters[] = [];

vi.mock('../../api', () => ({
  useContentSearch: (filters: SearchFilters) => {
    contentSearchCalls.push(filters);
    return {
      data: undefined,
      isLoading: false,
      isFetching: false,
      isFetchingNextPage: false,
      hasNextPage: false,
      error: null,
      fetchNextPage: vi.fn(),
    };
  },
  useSearchCapabilities: () => ({ data: undefined }),
  useSelectableSearchProfiles: () => ({ data: undefined }),
}));
vi.mock('../../store', () => ({
  useSearchPageSize: () => 50,
  useSearchActions: () => ({
    setQuery: vi.fn(),
    setFilters: vi.fn(),
    setProfileId: vi.fn(),
    setScope: vi.fn(),
  }),
}));
vi.mock('@/features/me/api/searchStateHooks', () => ({
  useRecordSearchHistory: () => ({ mutate: vi.fn() }),
}));
vi.mock('../useSearchTelemetry', () => ({
  useSearchTelemetry: () => ({ onResultClick: vi.fn() }),
}));

import { useSearchFeature } from '../index';

type State = Parameters<typeof useSearchFeature>[0];
const state = (over: Partial<State>): State => ({
  q: 'harbour',
  semantic: false,
  f: undefined,
  r: undefined,
  p: undefined,
  ...over,
});
const last = () => contentSearchCalls[contentSearchCalls.length - 1];

describe('useSearchFeature filters', () => {
  beforeEach(() => {
    contentSearchCalls.length = 0;
  });

  it('re-scopes the request when only `types` changes', () => {
    const f = {};
    const { rerender } = renderHook((s: State) => useSearchFeature(s), {
      initialProps: state({ f }),
    });
    expect(last()?.types).toBeUndefined();

    rerender(state({ f, types: ['asset', 'segment'] }));

    expect(last()?.types).toEqual(['asset', 'segment']);
  });

  it('keeps the filters identity when nothing the request reads changed', () => {
    const f = {};
    const { rerender } = renderHook((s: State) => useSearchFeature(s), {
      initialProps: state({ f, types: ['asset', 'segment'] }),
    });
    const first = last();
    // A NEW array of the same kinds must not re-fire the query.
    rerender(state({ f, types: ['asset', 'segment'] }));
    expect(last()).toBe(first);
  });
});
