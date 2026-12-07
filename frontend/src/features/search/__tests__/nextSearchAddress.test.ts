/**
 * What a new search inherits from the one before it.
 *
 * One table instead of a policy spread across the top bar, the route and the profile picker.
 * The bug this pins: one explicit pick of Entities stuck to every later, unrelated query.
 */
import { describe, expect, it } from 'vitest';
import {
  buildSearchHref,
  nextSearchAddress,
  withTransition,
  type SearchUrlState,
} from '../url-state';

const TAGS = 'fld-system-asset-tags';
const FORMAT = 'fld-system-asset-format';

/** A search the reader has refined in every way the address can express. */
const refined: Partial<SearchUrlState> = {
  q: 'harbour',
  semantic: true,
  profileId: 'sp-media',
  scope: 'entities',
  sort: 'createdAt',
  order: 'asc',
  f: { [TAGS]: ['live'] },
  r: { 'fld-duration': { min: '10' } },
  p: { [TAGS]: 'exists' },
  rel: 0.4,
};

describe('nextSearchAddress', () => {
  describe('new — a fresh query from the bar', () => {
    const next = nextSearchAddress(refined, { query: 'sunset', semantic: true }, 'new');

    it('keeps the profile and the semantic preference', () => {
      expect(next).toMatchObject({ q: 'sunset', profileId: 'sp-media', semantic: true });
    });

    it('drops the explicit scope, so the profile decides again', () => {
      expect(next.scope).toBeUndefined();
    });

    it('drops every refinement of the previous search', () => {
      for (const key of ['f', 'r', 'p', 'sort', 'order', 'rel'] as const) {
        expect(next[key], key).toBeUndefined();
      }
    });

    it('carries only the facet values compiled from the bar', () => {
      const withTokens = nextSearchAddress(
        refined,
        { query: 'sunset', facetValues: { [FORMAT]: ['mp4'] } },
        'new'
      );
      expect(withTokens.f).toEqual({ [FORMAT]: ['mp4'] });
    });

    it('writes assets for @ facet tokens, which are cut from q into f', () => {
      const withTokens = nextSearchAddress(
        refined,
        { query: 'sunset', facetValues: { [FORMAT]: ['mp4'] } },
        'new'
      );
      expect(withTokens.scope).toBe('assets');
      const withHash = nextSearchAddress(
        refined,
        { query: '#person', facetValues: { [FORMAT]: ['mp4'] } },
        'new'
      );
      expect(withHash.scope).toBeUndefined();
    });

    it('omits semantic when off, so the default is one address', () => {
      expect(nextSearchAddress({}, { query: 'x', semantic: false }, 'new')).toEqual({ q: 'x' });
    });
  });

  describe('edit — the reader changed the query on screen', () => {
    const next = nextSearchAddress(
      refined,
      { query: 'harbour night', semantic: true, facetValues: { [TAGS]: ['concert'] } },
      'edit'
    );

    it('keeps scope, sort and filters', () => {
      const plain = nextSearchAddress(refined, { query: 'harbour night', semantic: true }, 'edit');
      expect(plain.scope).toBe('entities');
      expect(next).toMatchObject({
        q: 'harbour night',
        // `@` facet tokens ask for the media side (search plan, @ grammar): an explicit
        // Entities becomes Assets; only an explicit All is kept.
        scope: 'assets',
        sort: 'createdAt',
        order: 'asc',
        r: refined.r,
        p: refined.p,
      });
    });

    it('merges bar facet values into the existing ones, canonically', () => {
      expect(next.f).toEqual({ [TAGS]: ['concert', 'live'] });
    });

    it('drops the relevance gate, which was a threshold over the previous query', () => {
      expect(next.rel).toBeUndefined();
    });
  });

  describe('profile-change', () => {
    const next = nextSearchAddress(refined, { profileId: 'sp-people' }, 'profile-change');

    it('keeps only the query text and the new profile', () => {
      expect(next).toEqual({ q: 'harbour', profileId: 'sp-people' });
    });

    it('follows the tenant default when the profile is cleared', () => {
      expect(nextSearchAddress(refined, { profileId: null }, 'profile-change')).toEqual({
        q: 'harbour',
      });
    });
  });
});

describe('buildSearchHref replays', () => {
  it('marks the navigation as a replay so the search box re-hydrates', () => {
    const href = buildSearchHref({ query: 'harbour' });
    expect(href.state({ __TSR_index: 3 })).toEqual({ __TSR_index: 3, searchReplay: true });
  });
});

describe('withTransition', () => {
  it('tags the origin and drops a stale replay marker', () => {
    expect(withTransition('edit')({ __TSR_index: 1, searchReplay: true })).toEqual({
      __TSR_index: 1,
      searchTransition: 'edit',
    });
  });
});
