/**
 * Presence filters — "has a value" / "no value" (plan item 12).
 *
 * The thing worth pinning is that ONE vocabulary travels the whole way: URL param, store
 * filters, request body, chip label. Ranges need a translation (`min`/`max` in the address,
 * `gte`/`lte` in the body) and that translation is a documented single point of failure; presence
 * deliberately has none, so these tests assert the absence of one.
 */

import { describe, expect, it } from 'vitest';
import { buildContentSearchBody } from '../api';
import {
  buildSearchHref,
  canonicalizeFacetPresence,
  searchUrlSchema,
  setFacetPresenceInUrl,
} from '../url-state';
import type { SearchFilters, SearchSort } from '../types';

const SORT: SearchSort = { field: 'relevance', order: 'desc' };
const TAGS = 'fld-system-asset-tags';
const STATUS = 'fld-system-asset-status';

describe('canonicalizeFacetPresence', () => {
  it('sorts field ids so one state has one address', () => {
    // Same reason as values: the URL feeds the react-query key, so two orderings of the same
    // filter would miss the cache and refetch identical data.
    expect(Object.keys(canonicalizeFacetPresence({ b: 'exists', a: 'missing' })!)).toEqual([
      'a',
      'b',
    ]);
  });

  it('drops a mode that is not one of the two', () => {
    expect(canonicalizeFacetPresence({ [TAGS]: 'present' as never })).toBeUndefined();
  });

  it('returns undefined rather than an empty object', () => {
    // An empty map in the address would be a filter that narrows nothing, and would make
    // "never set" and "cleared" two URLs for one result set.
    expect(canonicalizeFacetPresence({})).toBeUndefined();
  });
});

describe('setFacetPresenceInUrl', () => {
  it('sets a mode', () => {
    expect(setFacetPresenceInUrl(undefined, TAGS, 'missing')).toEqual({ [TAGS]: 'missing' });
  });

  it('switches between the two modes', () => {
    // A field cannot both have and lack a value, so this replaces rather than accumulating.
    expect(setFacetPresenceInUrl({ [TAGS]: 'missing' }, TAGS, 'exists')).toEqual({
      [TAGS]: 'exists',
    });
  });

  it('clears when the active mode is re-applied, so the control is a toggle', () => {
    expect(setFacetPresenceInUrl({ [TAGS]: 'missing' }, TAGS, 'missing')).toBeUndefined();
  });

  it('clears explicitly on null', () => {
    expect(setFacetPresenceInUrl({ [TAGS]: 'missing', [STATUS]: 'exists' }, TAGS, null)).toEqual({
      [STATUS]: 'exists',
    });
  });
});

describe('the URL schema', () => {
  it('parses a presence param', () => {
    const parsed = searchUrlSchema.parse({ p: { [TAGS]: 'missing' } });
    expect(parsed.p).toEqual({ [TAGS]: 'missing' });
  });

  it('drops a stale mode from an old bookmark rather than failing the route', () => {
    // Reading is permissive everywhere in this module: a stale bookmark must still load the
    // search it can express.
    const parsed = searchUrlSchema.parse({ q: 'sunset', p: 'nonsense' });
    expect(parsed.q).toBe('sunset');
    expect(parsed.p).toBeUndefined();
  });

  it('leaves the param absent when nothing is set', () => {
    expect(searchUrlSchema.parse({ q: 'sunset' }).p).toBeUndefined();
  });
});

describe('buildContentSearchBody', () => {
  const filters = (over: Partial<SearchFilters> = {}): SearchFilters => ({
    query: 'sunset',
    facetValues: {},
    facetRanges: {},
    ...over,
  });

  it('sends presence under filters, with the same two mode strings', () => {
    // No translation layer, unlike ranges. The mode the user clicked is the mode on the wire.
    const body = buildContentSearchBody(
      filters({ facetPresence: { [TAGS]: 'missing' } }),
      SORT,
      20
    );
    expect(body.filters?.presence).toEqual({ [TAGS]: 'missing' });
  });

  it('omits filters entirely when nothing is set', () => {
    expect(buildContentSearchBody(filters(), SORT, 20).filters).toBeUndefined();
  });

  it('sends presence even when there are no values or ranges', () => {
    // The regression this guards: the `filters` key used to be gated on values-or-ranges, so a
    // presence-only search would have gone out unfiltered and returned a plausible full page.
    const body = buildContentSearchBody(filters({ facetPresence: { [TAGS]: 'exists' } }), SORT, 20);
    expect(body.filters).toEqual({ values: {}, ranges: {}, presence: { [TAGS]: 'exists' } });
  });

  it('carries presence alongside values', () => {
    const body = buildContentSearchBody(
      filters({ facetValues: { [STATUS]: ['active'] }, facetPresence: { [TAGS]: 'missing' } }),
      SORT,
      20
    );
    expect(body.filters?.values).toEqual({ [STATUS]: ['active'] });
    expect(body.filters?.presence).toEqual({ [TAGS]: 'missing' });
  });
});

describe('buildSearchHref', () => {
  it('replays a saved presence filter', () => {
    // Without this a saved "untagged assets" would reopen WIDER than the search that was
    // saved — the exact failure already fixed for values and ranges.
    const href = buildSearchHref({
      query: 'sunset',
      filters: { presence: { [TAGS]: 'missing' } },
    });
    expect(href.search.p).toEqual({ [TAGS]: 'missing' });
  });

  it('ignores an unusable persisted mode', () => {
    const href = buildSearchHref({ query: 'x', filters: { presence: { [TAGS]: 'whatever' } } });
    expect(href.search.p).toBeUndefined();
  });

  it('leaves the param out for a record saved before presence existed', () => {
    const href = buildSearchHref({ query: 'x', filters: { values: { [STATUS]: ['active'] } } });
    expect(href.search.p).toBeUndefined();
    expect(href.search.f).toEqual({ [STATUS]: ['active'] });
  });
});
