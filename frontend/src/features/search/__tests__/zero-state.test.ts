/**
 * Zero-result recovery — which options apply, and in what order.
 *
 * The page used to say "No results found" on one path and nothing at all on the other, against
 * aggregated guidance putting abandonment after a zero-result page at roughly 69%. Everything
 * offered here is derived from what the response already carries, so these rules are the whole
 * feature and are worth asserting directly.
 *
 * Two behaviours are load-bearing:
 *
 * - **`emptyLibrary` is not a failed search.** An empty query with no filters returns everything
 *   newest-first, so zero rows means there is nothing to find. Offering "clear filters" or
 *   "match any word" there would be nonsense.
 * - **Relaxation uses the comma operator**, which is already this grammar's user-facing OR — so
 *   the relaxed query is one the user could have typed, which is what makes it honest to put in
 *   the search box, in the URL and in history.
 */

import { describe, expect, it } from 'vitest';
import {
  buildZeroState,
  relaxToAny,
  splitQueryTerms,
  userVisibleExplanations,
} from '../zero-state';

const TAGS = 'fld-system-asset-tags';
const DURATION = 'fld-system-asset-duration';

const base = {
  query: '',
  facetValues: {} as Record<string, string[]>,
  facetRanges: {} as Record<string, { min?: string; max?: string }>,
};

describe('splitQueryTerms', () => {
  it('splits on whitespace', () => {
    expect(splitQueryTerms('sunset concert reel')).toEqual(['sunset', 'concert', 'reel']);
  });

  it('keeps a quoted phrase whole', () => {
    // Breaking the phrase would change what the user asked for rather than widening it.
    expect(splitQueryTerms('"live concert" sunset')).toEqual(['"live concert"', 'sunset']);
  });

  it('collapses runs of whitespace', () => {
    expect(splitQueryTerms('  a   b  ')).toEqual(['a', 'b']);
  });

  it('returns nothing for blank input', () => {
    expect(splitQueryTerms('   ')).toEqual([]);
  });
});

describe('relaxToAny', () => {
  it('joins terms with the comma operator', () => {
    expect(relaxToAny('sunset concert reel')).toBe('sunset, concert, reel');
  });

  it('preserves a quoted phrase as one alternative', () => {
    expect(relaxToAny('"live concert" sunset')).toBe('"live concert", sunset');
  });

  it('returns null for a single term, which has nothing to relax', () => {
    expect(relaxToAny('sunset')).toBeNull();
    expect(relaxToAny('  sunset  ')).toBeNull();
  });

  it('returns null for a blank query', () => {
    expect(relaxToAny('')).toBeNull();
  });

  it('returns null when the query already carries a comma', () => {
    // It already has alternatives; re-offering would produce the same search.
    expect(relaxToAny('sunset, concert')).toBeNull();
  });
});

describe('userVisibleExplanations', () => {
  it('keeps only what the server marked user-visible', () => {
    const out = userVisibleExplanations([
      { userVisible: true, detail: 'shown' },
      { userVisible: false, detail: 'internal' },
      { detail: 'unflagged' },
    ]);
    expect(out).toEqual(['shown']);
  });

  it('prefers the server sentence over the reason code', () => {
    const out = userVisibleExplanations([
      { userVisible: true, reason: 'fieldNotExposedByProfile', detail: 'selection ignored' },
    ]);
    expect(out).toEqual(['selection ignored']);
  });

  it('lists a sentence shared by several channels once', () => {
    // One degradation per vector channel carries the same server sentence; listing it once
    // per channel reads as an error and gives the rendered rows duplicate React keys.
    const out = userVisibleExplanations([
      { userVisible: true, detail: 'vector lanes cannot be field sorted' },
      { userVisible: true, detail: 'vector lanes cannot be field sorted' },
      { userVisible: true, detail: 'vector lanes cannot be field sorted' },
      { userVisible: true, detail: 'other' },
    ]);
    expect(out).toEqual(['vector lanes cannot be field sorted', 'other']);
  });

  it('falls back to the reason when there is no sentence', () => {
    expect(userVisibleExplanations([{ userVisible: true, reason: 'someReason' }])).toEqual([
      'someReason',
    ]);
  });

  it('never surfaces the raw kind, which is an enum name', () => {
    expect(userVisibleExplanations([{ userVisible: true, kind: 'fieldNotProvisioned' }])).toEqual(
      []
    );
  });

  it('tolerates an absent list', () => {
    expect(userVisibleExplanations()).toEqual([]);
  });
});

describe('buildZeroState', () => {
  describe('an empty library is not a failed search', () => {
    it('reports emptyLibrary for no query and no filters', () => {
      const model = buildZeroState({ ...base });
      expect(model.cause).toBe('emptyLibrary');
      expect(model.actions).toEqual([]);
    });

    it('offers nothing there even when history exists', () => {
      expect(buildZeroState({ ...base, hasHistory: true }).actions).toEqual([]);
    });

    it('is NOT emptyLibrary when a filter is set with no query', () => {
      // Browsing with a filter that matched nothing is a recoverable narrowing.
      const model = buildZeroState({ ...base, facetValues: { [TAGS]: ['live'] } });
      expect(model.cause).toBe('filters');
    });
  });

  describe('filters are the first suspect', () => {
    it('leads with clearFilters and counts them', () => {
      const model = buildZeroState({
        ...base,
        query: 'sunset concert',
        facetValues: { [TAGS]: ['live'] },
        facetRanges: { [DURATION]: { min: '10' } },
        implicitOperator: 'and',
      });
      expect(model.cause).toBe('filters');
      expect(model.actions[0]).toEqual({ kind: 'clearFilters', filterCount: 2 });
    });

    it('does not count an empty selection as a filter', () => {
      const model = buildZeroState({ ...base, query: 'x', facetValues: { [TAGS]: [] } });
      expect(model.actions.some((a) => a.kind === 'clearFilters')).toBe(false);
    });

    it('outranks a narrow query as the reported cause', () => {
      const model = buildZeroState({
        ...base,
        query: 'a b c',
        facetValues: { [TAGS]: ['live'] },
        implicitOperator: 'and',
      });
      expect(model.cause).toBe('filters');
      // Both actions are still offered; only the headline is about filters.
      expect(model.actions.map((a) => a.kind)).toEqual(['clearFilters', 'relaxToAny']);
    });
  });

  describe('the server explanation outranks our guess', () => {
    it('reports degraded when a user-visible degradation exists and no filter is set', () => {
      const model = buildZeroState({
        ...base,
        query: 'sunset',
        degradations: [{ userVisible: true, detail: 'a facet could not be bound' }],
      });
      expect(model.cause).toBe('degraded');
      expect(model.explanations).toEqual(['a facet could not be bound']);
    });

    it('ignores a degradation the server did not mark visible', () => {
      const model = buildZeroState({
        ...base,
        query: 'sunset',
        degradations: [{ userVisible: false, detail: 'internal' }],
      });
      expect(model.cause).toBe('noMatch');
      expect(model.explanations).toEqual([]);
    });
  });

  describe('relaxation is offered only where it would change the query', () => {
    it('offers it for a multi-term query under an AND implicit operator', () => {
      const model = buildZeroState({
        ...base,
        query: 'sunset concert',
        implicitOperator: 'and',
      });
      expect(model.cause).toBe('narrowQuery');
      expect(model.actions).toContainEqual({
        kind: 'relaxToAny',
        query: 'sunset, concert',
      });
    });

    it('does NOT offer it under an OR implicit operator', () => {
      // The words are already alternatives; the button would re-run the same search.
      const model = buildZeroState({ ...base, query: 'sunset concert', implicitOperator: 'or' });
      expect(model.actions.some((a) => a.kind === 'relaxToAny')).toBe(false);
      expect(model.cause).toBe('noMatch');
    });

    it('does not offer it when the operator is unknown', () => {
      const model = buildZeroState({ ...base, query: 'sunset concert' });
      expect(model.actions.some((a) => a.kind === 'relaxToAny')).toBe(false);
    });

    it('does not offer it for a single term', () => {
      const model = buildZeroState({ ...base, query: 'sunset', implicitOperator: 'and' });
      expect(model.actions.some((a) => a.kind === 'relaxToAny')).toBe(false);
      expect(model.cause).toBe('noMatch');
    });
  });

  describe('the way out is offered last', () => {
    it('appends recentSearches when history exists', () => {
      const model = buildZeroState({
        ...base,
        query: 'a b',
        facetValues: { [TAGS]: ['live'] },
        implicitOperator: 'and',
        hasHistory: true,
      });
      expect(model.actions.map((a) => a.kind)).toEqual([
        'clearFilters',
        'relaxToAny',
        'recentSearches',
      ]);
    });

    it('omits it when the user has no history to fall back to', () => {
      const model = buildZeroState({ ...base, query: 'sunset', hasHistory: false });
      expect(model.actions).toEqual([]);
    });
  });
});
