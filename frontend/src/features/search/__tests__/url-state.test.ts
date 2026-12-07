/**
 * The search address contract.
 *
 * Two properties matter beyond "it parses":
 *
 * 1. **One filter state has one address.** `defaultStringifySearch` preserves key insertion
 *    order, so `{a, b}` and `{b, a}` would be the same filter at two URLs — and since the
 *    address feeds `useContentSearch`'s react-query key, that is a cache miss and a refetch
 *    of identical data. Canonicalization is what prevents it, so it is asserted directly
 *    against the router's own serializer rather than trusted.
 * 2. **A stale bookmark still loads.** A profile revision can retire a field an old link
 *    still names, so parsing is permissive per entry: a bad entry costs that entry, never
 *    the route.
 */

import { describe, expect, it } from 'vitest';
import {
  defaultParseSearch as parseSearch,
  defaultStringifySearch as stringifySearch,
} from '@tanstack/react-router';
import {
  buildSearchHref,
  canonicalizeFacetRanges,
  canonicalizeFacetValues,
  clearFacetRangeInUrl,
  markSearchReplay,
  searchUrlSchema,
  setFacetRangeInUrl,
  sortFromUrl,
  toggleFacetValueInUrl,
} from '../url-state';

const TAGS = 'fld-system-asset-tags';
const CODEC = 'fld-system-asset-video-codec';
const DURATION = 'fld-system-asset-duration';

describe('searchUrlSchema', () => {
  it('keeps the existing q and semantic contract', () => {
    expect(searchUrlSchema.parse({ q: 'sunset', semantic: 'true' })).toMatchObject({
      q: 'sunset',
      semantic: true,
    });
  });

  it('accepts the string form of semantic, so a pasted link is not downgraded', () => {
    expect(searchUrlSchema.parse({ semantic: 'false' }).semantic).toBe(false);
    expect(searchUrlSchema.parse({ semantic: true }).semantic).toBe(true);
    expect(searchUrlSchema.parse({}).semantic).toBe(false);
  });

  it('accepts profileId, which the previous schema silently stripped', () => {
    // The bug this fixes: SearchHistoryCard built `?profileId=…` and the route dropped it.
    expect(searchUrlSchema.parse({ profileId: 'sp-content' }).profileId).toBe('sp-content');
  });

  it('accepts facet values and ranges', () => {
    const parsed = searchUrlSchema.parse({
      f: { [TAGS]: ['live'] },
      r: { [DURATION]: { min: '10' } },
    });
    expect(parsed.f).toEqual({ [TAGS]: ['live'] });
    expect(parsed.r).toEqual({ [DURATION]: { min: '10' } });
  });

  it('treats an empty string param as absent rather than as a filter', () => {
    expect(searchUrlSchema.parse({ profileId: '', sort: '  ' })).toMatchObject({
      profileId: undefined,
      sort: undefined,
    });
  });

  describe('a stale or hostile address still loads', () => {
    it('drops an unusable facet entry without failing the route', () => {
      const parsed = searchUrlSchema.parse({
        f: { [TAGS]: ['live'], [CODEC]: 'not-an-array' },
      });
      expect(parsed.f).toEqual({ [TAGS]: ['live'] });
    });

    it('drops a malformed range entry without failing the route', () => {
      const parsed = searchUrlSchema.parse({
        r: { [DURATION]: { min: '10' }, [CODEC]: 'nonsense' },
      });
      expect(parsed.r).toEqual({ [DURATION]: { min: '10' } });
    });

    it('drops an entirely wrong f/r type without failing the route', () => {
      expect(searchUrlSchema.parse({ f: 'nope', r: 7 })).toMatchObject({
        f: undefined,
        r: undefined,
      });
    });

    it('ignores an unknown order rather than rejecting the address', () => {
      expect(searchUrlSchema.parse({ order: 'sideways' }).order).toBeUndefined();
    });

    it('accepts any sort field id, because the profile — not the client — is the authority', () => {
      expect(searchUrlSchema.parse({ sort: CODEC }).sort).toBe(CODEC);
    });
  });
});

describe('canonicalization gives one address per filter state', () => {
  it('sorts field ids so click order does not change the address', () => {
    const a = canonicalizeFacetValues({ [TAGS]: ['live'], [CODEC]: ['h264'] });
    const b = canonicalizeFacetValues({ [CODEC]: ['h264'], [TAGS]: ['live'] });
    expect(stringifySearch({ f: a })).toBe(stringifySearch({ f: b }));
  });

  it('sorts values within a field for the same reason', () => {
    const a = canonicalizeFacetValues({ [TAGS]: ['live', 'concert'] });
    const b = canonicalizeFacetValues({ [TAGS]: ['concert', 'live'] });
    expect(stringifySearch({ f: a })).toBe(stringifySearch({ f: b }));
  });

  it('proves the serializer does NOT do this on its own', () => {
    // The reason canonicalization exists. If this ever fails, the router started
    // canonicalizing and this module could be simplified.
    expect(stringifySearch({ f: { a: ['1'], b: ['2'] } })).not.toBe(
      stringifySearch({ f: { b: ['2'], a: ['1'] } })
    );
  });

  it('de-duplicates repeated values', () => {
    expect(canonicalizeFacetValues({ [TAGS]: ['live', 'live'] })).toEqual({ [TAGS]: ['live'] });
  });

  it('returns undefined for an empty selection, so "cleared" is the bare address', () => {
    // Not `{}`: an empty object would serialize as a param, making "no filter" and
    // "filter cleared" two addresses for one result set.
    expect(canonicalizeFacetValues({})).toBeUndefined();
    expect(canonicalizeFacetValues({ [TAGS]: [] })).toBeUndefined();
    expect(canonicalizeFacetValues({ [TAGS]: [''] })).toBeUndefined();
  });

  it('returns undefined for a range with no bound', () => {
    expect(canonicalizeFacetRanges({ [DURATION]: {} })).toBeUndefined();
    expect(canonicalizeFacetRanges({ [DURATION]: { min: '', max: undefined } })).toBeUndefined();
  });

  it('orders min before max so two equal ranges serialize alike', () => {
    const a = canonicalizeFacetRanges({ [DURATION]: { min: '1', max: '2' } });
    const b = canonicalizeFacetRanges({ [DURATION]: { max: '2', min: '1' } });
    expect(stringifySearch({ r: a })).toBe(stringifySearch({ r: b }));
  });
});

describe('round-tripping through the router serializer', () => {
  it('survives a full filtered address', () => {
    const state = {
      q: 'sunset concert',
      semantic: true,
      profileId: 'sp-content',
      sort: CODEC,
      order: 'asc' as const,
      f: canonicalizeFacetValues({ [TAGS]: ['live', 'concert'] }),
      r: canonicalizeFacetRanges({ [DURATION]: { min: '10', max: '20' } }),
    };
    const parsed = searchUrlSchema.parse(parseSearch(stringifySearch(state)));
    expect(parsed).toEqual(state);
  });

  it('survives values containing the characters a delimiter scheme would split on', () => {
    // Why facets are JSON and not `?field=a,b`: corpus values are arbitrary strings.
    const values = { [TAGS]: ['concert, live', 'a:b', 'x;y', '#ted calder'] };
    const state = { f: canonicalizeFacetValues(values) };
    const parsed = searchUrlSchema.parse(parseSearch(stringifySearch(state)));
    expect(parsed.f?.[TAGS]).toEqual([...values[TAGS]].sort());
  });

  it('survives a field id containing a dot', () => {
    // Dotted field ids reach the client — see `facetLabelKey`, which exists for them.
    const state = { f: canonicalizeFacetValues({ 'content.documentKind': ['asset'] }) };
    expect(searchUrlSchema.parse(parseSearch(stringifySearch(state))).f).toEqual(state.f);
  });

  it('does not let a facet field id collide with a reserved param', () => {
    // Namespacing under `f` is what makes this safe: a facet whose id were `sort` would
    // overwrite the sort if field ids sat at the top level.
    const state = { sort: CODEC, f: canonicalizeFacetValues({ sort: ['x'] }) };
    const parsed = searchUrlSchema.parse(parseSearch(stringifySearch(state)));
    expect(parsed.sort).toBe(CODEC);
    expect(parsed.f).toEqual({ sort: ['x'] });
  });
});

describe('toggleFacetValueInUrl', () => {
  it('adds a value', () => {
    expect(toggleFacetValueInUrl(undefined, TAGS, 'live')).toEqual({ [TAGS]: ['live'] });
  });

  it('removes a value that is present', () => {
    expect(toggleFacetValueInUrl({ [TAGS]: ['live', 'concert'] }, TAGS, 'live')).toEqual({
      [TAGS]: ['concert'],
    });
  });

  it('returns undefined when the last value of the last field goes', () => {
    expect(toggleFacetValueInUrl({ [TAGS]: ['live'] }, TAGS, 'live')).toBeUndefined();
  });

  it('leaves other fields untouched', () => {
    expect(toggleFacetValueInUrl({ [CODEC]: ['h264'] }, TAGS, 'live')).toEqual({
      [CODEC]: ['h264'],
      [TAGS]: ['live'],
    });
  });
});

describe('setFacetRangeInUrl / clearFacetRangeInUrl', () => {
  it('sets a bound', () => {
    expect(setFacetRangeInUrl(undefined, DURATION, { min: '10' })).toEqual({
      [DURATION]: { min: '10' },
    });
  });

  it('clears the entry when both bounds are blanked', () => {
    expect(
      setFacetRangeInUrl({ [DURATION]: { min: '10' } }, DURATION, { min: '', max: '' })
    ).toBeUndefined();
  });

  it('removes one field and keeps the rest', () => {
    expect(
      clearFacetRangeInUrl({ [DURATION]: { min: '1' }, other: { max: '9' } }, DURATION)
    ).toEqual({ other: { max: '9' } });
  });

  it('is a no-op on an absent range', () => {
    expect(clearFacetRangeInUrl(undefined, DURATION)).toBeUndefined();
  });
});

describe('sortFromUrl', () => {
  it('defaults to relevance/desc, matching the pre-URL store default', () => {
    expect(sortFromUrl({ sort: undefined, order: undefined })).toEqual({
      field: 'relevance',
      order: 'desc',
    });
  });

  it('uses the address when present', () => {
    expect(sortFromUrl({ sort: CODEC, order: 'asc' })).toEqual({ field: CODEC, order: 'asc' });
  });
});

describe('buildSearchHref — the replay path that was broken', () => {
  it('carries the filters a saved search persisted', () => {
    const href = buildSearchHref({
      query: 'sunset',
      profileId: 'sp-content',
      filters: { values: { [TAGS]: ['live'] } },
    });
    expect(href).toEqual({
      to: '/search',
      search: { q: 'sunset', profileId: 'sp-content', f: { [TAGS]: ['live'] } },
      state: markSearchReplay,
    });
  });

  it('translates the persisted query vocabulary into the address vocabulary', () => {
    // Persisted filters hold what was SENT to the API, so ranges arrive as gte/lte.
    const href = buildSearchHref({
      query: 'x',
      filters: { ranges: { [DURATION]: { gte: '10', lte: '20' } } },
    });
    expect(href.search.r).toEqual({ [DURATION]: { min: '10', max: '20' } });
  });

  it('prefers min/max when a client already wrote the address vocabulary', () => {
    const href = buildSearchHref({
      query: 'x',
      filters: { ranges: { [DURATION]: { min: '1', gte: '99' } } },
    });
    expect(href.search.r).toEqual({ [DURATION]: { min: '1' } });
  });

  it('omits every absent part rather than emitting empty params', () => {
    expect(buildSearchHref({ query: 'x' })).toEqual({
      to: '/search',
      search: { q: 'x' },
      state: markSearchReplay,
    });
    expect(buildSearchHref({ query: '', profileId: null, filters: null })).toEqual({
      to: '/search',
      search: {},
      state: markSearchReplay,
    });
  });

  it('produces an address the route schema accepts', () => {
    const { search } = buildSearchHref({
      query: 'sunset',
      profileId: 'sp-content',
      filters: { values: { [TAGS]: ['live'] }, ranges: { [DURATION]: { gte: '10' } } },
    });
    const parsed = searchUrlSchema.parse(search);
    expect(parsed).toMatchObject({
      q: 'sunset',
      profileId: 'sp-content',
      f: { [TAGS]: ['live'] },
      r: { [DURATION]: { min: '10' } },
    });
  });
});
