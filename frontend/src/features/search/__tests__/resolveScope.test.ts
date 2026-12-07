/**
 * The search scope rules (Concept C), and what the pill previews while typing.
 */
import { describe, it, expect } from 'vitest';
import {
  hasEntityRail,
  previewScope,
  resolveScope,
  submittedScope,
} from '@/features/search/lens/resolveScope';
import type { SearchCapabilities } from '@/features/search/types';

type Scope = NonNullable<SearchCapabilities['scope']>;

/** A profile WITH an entity rail (`entities` is a servable scope), or without one. */
const caps = (scope: Partial<Scope> | undefined) =>
  ({
    scope: scope
      ? { available: ['all', 'assets', 'entities'], userSelectable: true, ...scope }
      : { available: ['all', 'assets'] },
  }) as unknown as SearchCapabilities;

describe('resolveScope', () => {
  it('is assets, unselectable, when the profile has no entity rail', () => {
    const r = resolveScope({
      urlScope: 'entities',
      capabilities: caps(undefined),
      hasEntityTokens: true,
    });
    expect(r).toEqual({
      scope: 'assets',
      entitiesAvailable: false,
      selectable: false,
      source: 'unavailable',
    });
  });

  it('any # token makes the query entities, whatever the URL or profile say', () => {
    const r = resolveScope({
      urlScope: 'assets',
      capabilities: caps({ defaultScope: 'assets' }),
      hasEntityTokens: true,
    });
    expect(r.scope).toBe('entities');
    expect(r.source).toBe('query');
  });

  it('an explicit all is kept when # tokens are present: both sides are already shown', () => {
    const r = resolveScope({ urlScope: 'all', capabilities: caps({}), hasEntityTokens: true });
    expect(r.scope).toBe('all');
    expect(r.source).toBe('url');
  });

  it('the URL wins over the profile when the reader may choose', () => {
    const r = resolveScope({
      urlScope: 'assets',
      capabilities: caps({ defaultScope: 'entities' }),
      hasEntityTokens: false,
    });
    expect(r).toMatchObject({ scope: 'assets', source: 'url', selectable: true });
  });

  it('ignores the URL when the profile pins the scope', () => {
    const r = resolveScope({
      urlScope: 'assets',
      capabilities: caps({ defaultScope: 'entities', userSelectable: false }),
      hasEntityTokens: false,
    });
    expect(r).toMatchObject({ scope: 'entities', source: 'profile', selectable: false });
  });

  it('a pinned assets profile is not switched to entities by # tokens', () => {
    const r = resolveScope({
      urlScope: undefined,
      capabilities: caps({ defaultScope: 'assets', userSelectable: false }),
      hasEntityTokens: true,
    });
    expect(r).toMatchObject({ scope: 'assets', source: 'profile' });
  });

  it('a pinned all profile keeps all even with # tokens', () => {
    const r = resolveScope({
      urlScope: 'assets',
      capabilities: caps({ defaultScope: 'all', userSelectable: false }),
      hasEntityTokens: true,
    });
    expect(r).toMatchObject({ scope: 'all', source: 'profile' });
  });

  it('all (and unset) opens both sides for free text, matching SearchScope.ALL', () => {
    for (const preset of ['all', undefined] as const) {
      const r = resolveScope({
        urlScope: undefined,
        capabilities: caps({ defaultScope: preset }),
        hasEntityTokens: false,
      });
      expect(r).toMatchObject({ scope: 'all', source: 'profile' });
    }
  });

  it('a # token opens entities from the all default', () => {
    const r = resolveScope({
      urlScope: undefined,
      capabilities: caps({ defaultScope: 'all' }),
      hasEntityTokens: true,
    });
    expect(r).toMatchObject({ scope: 'entities', source: 'query' });
  });

  it('withdraws a query-derived scope once the last # token is gone', () => {
    // Backspacing the last `#` token: the same inputs minus `hasEntityTokens`.
    const before = resolveScope({
      urlScope: undefined,
      capabilities: caps({ defaultScope: 'all' }),
      hasEntityTokens: true,
    });
    const after = resolveScope({
      urlScope: undefined,
      capabilities: caps({ defaultScope: 'all' }),
      hasEntityTokens: false,
    });
    expect(before.scope).toBe('entities');
    expect(after).toMatchObject({ scope: 'all', source: 'profile' });
  });

  it('honours an explicit all from the URL', () => {
    const r = resolveScope({
      urlScope: 'all',
      capabilities: caps({ defaultScope: 'all' }),
      hasEntityTokens: false,
    });
    expect(r).toMatchObject({ scope: 'all', source: 'url' });
  });

  it("maps the profile's explicit defaultScope values", () => {
    expect(
      resolveScope({
        urlScope: undefined,
        capabilities: caps({ defaultScope: 'assets' }),
        hasEntityTokens: false,
      }).scope
    ).toBe('assets');
    expect(
      resolveScope({
        urlScope: undefined,
        capabilities: caps({ defaultScope: 'entities' }),
        hasEntityTokens: false,
      }).scope
    ).toBe('entities');
  });
});

describe('previewScope — what the pill shows while typing', () => {
  it('previews entities for any # token: lone, type, half-typed name, named entity, with text', () => {
    expect(previewScope('#', 'all')).toBe('entities');
    expect(previewScope('#person', 'assets')).toBe('entities');
    expect(previewScope('#dana', 'all')).toBe('entities');
    expect(previewScope('#person #location', 'all')).toBe('entities');
    // A named entity is on the entity side too — media are asked for with @.
    expect(previewScope('#person:"Dana Rivers"', 'all')).toBe('entities');
    expect(previewScope('#person:entity-abc', 'assets')).toBe('entities');
    expect(previewScope('#person interview', 'assets')).toBe('entities');
  });

  it('previews assets for an @ token with no # token: @ is the media side', () => {
    expect(previewScope('@topic', 'all')).toBe('assets');
    expect(previewScope('@topic:Politics election', 'all')).toBe('assets');
    expect(previewScope('@format:mp4 sunset', 'entities')).toBe('assets');
    expect(previewScope('@person:Dana #topic', 'all')).toBe('entities');
  });

  it('keeps an explicit all for either sigil, as resolveScope does', () => {
    expect(previewScope('@topic:Politics', 'all', true)).toBe('all');
    expect(previewScope('#person', 'all', true)).toBe('all');
    expect(previewScope('@topic', 'entities', true)).toBe('assets');
  });

  it('a lone @ and an @ inside a word are text', () => {
    expect(previewScope('@', 'all')).toBe('all');
    expect(previewScope('mail me@example.com', 'all')).toBe('all');
  });

  it('keeps the current scope for ordinary text, a # inside a word, and empty input', () => {
    expect(previewScope('sunset over the ocean', 'all')).toBe('all');
    expect(previewScope('c#sharp tutorial', 'assets')).toBe('assets');
    expect(previewScope('', 'entities')).toBe('entities');
    expect(previewScope('   ', 'all')).toBe('all');
  });
});

describe('the scope policy', () => {
  it('a profile may default to all, which the old lens could not express', () => {
    const r = resolveScope({
      urlScope: undefined,
      capabilities: caps({ defaultScope: 'all' }),
      hasEntityTokens: false,
    });
    expect(r).toMatchObject({ scope: 'all', source: 'profile' });
  });

  it('entity availability comes from the servable scopes, not a stored flag', () => {
    expect(hasEntityRail(caps({}))).toBe(true);
    expect(hasEntityRail(caps(undefined))).toBe(false);
    expect(hasEntityRail(undefined)).toBe(false);
  });

  describe('the @ grammar (media side)', () => {
    const allDefault = caps({ defaultScope: 'all' });

    it('@ tokens switch the profile default all to assets', () => {
      const r = resolveScope({
        urlScope: undefined,
        capabilities: allDefault,
        hasEntityTokens: false,
        hasMediaTokens: true,
      });
      expect(r).toMatchObject({ scope: 'assets', source: 'query' });
    });

    it('@ tokens switch an explicit entities to assets', () => {
      const r = resolveScope({
        urlScope: 'entities',
        capabilities: allDefault,
        hasEntityTokens: false,
        hasMediaTokens: true,
      });
      expect(r).toMatchObject({ scope: 'assets', source: 'query' });
    });

    it('an explicit all is kept with @ tokens, as with # tokens', () => {
      const r = resolveScope({
        urlScope: 'all',
        capabilities: allDefault,
        hasEntityTokens: false,
        hasMediaTokens: true,
      });
      expect(r).toMatchObject({ scope: 'all', source: 'url' });
    });

    it('# wins over @ when both are present', () => {
      const r = resolveScope({
        urlScope: undefined,
        capabilities: allDefault,
        hasEntityTokens: true,
        hasMediaTokens: true,
      });
      expect(r.scope).toBe('entities');
    });

    it('is withdrawn once the last @ token is gone', () => {
      const r = resolveScope({
        urlScope: undefined,
        capabilities: allDefault,
        hasEntityTokens: false,
        hasMediaTokens: false,
      });
      expect(r).toMatchObject({ scope: 'all', source: 'profile' });
    });

    it('a pinned profile is not switched by @ tokens', () => {
      const r = resolveScope({
        urlScope: undefined,
        capabilities: caps({ defaultScope: 'all', userSelectable: false }),
        hasEntityTokens: false,
        hasMediaTokens: true,
      });
      expect(r).toMatchObject({ scope: 'all', source: 'profile' });
    });
  });
});

describe('submittedScope — @ facet tokens cut from q at submit', () => {
  it('writes assets when the bar compiled facet values and no # token remains', () => {
    expect(
      submittedScope({ query: 'sunset', facetValues: { fmt: ['mp4'] }, chosen: undefined })
    ).toBe('assets');
    expect(submittedScope({ query: '', facetValues: { fmt: ['mp4'] }, chosen: undefined })).toBe(
      'assets'
    );
  });

  it('leaves the scope derived without facet tokens or with a # token', () => {
    expect(submittedScope({ query: 'sunset', facetValues: {}, chosen: undefined })).toBe(undefined);
    expect(submittedScope({ query: 'x', facetValues: { fmt: [] }, chosen: undefined })).toBe(
      undefined
    );
    expect(
      submittedScope({ query: '#person', facetValues: { fmt: ['mp4'] }, chosen: undefined })
    ).toBe(undefined);
  });

  it('keeps an explicit all, and turns an explicit entities into assets', () => {
    expect(submittedScope({ query: 'x', facetValues: { fmt: ['mp4'] }, chosen: 'all' })).toBe(
      'all'
    );
    expect(submittedScope({ query: 'x', facetValues: { fmt: ['mp4'] }, chosen: 'entities' })).toBe(
      'assets'
    );
    expect(submittedScope({ query: 'x', facetValues: {}, chosen: 'entities' })).toBe('entities');
  });
});
