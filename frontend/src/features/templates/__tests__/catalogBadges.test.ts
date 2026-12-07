/**
 * The three catalog badges and the row treatments they imply.
 *
 * These assertions are about honesty rather than appearance. The two that matter
 * most:
 *
 * * a **region-restricted** entry must not pick up the de-emphasis treatment,
 *   because dimming it tells the user a live, openable entry is broken;
 * * badges must come from **server state**, so a test that passes when the entry
 *   carries only `allowedRegions` would mean the frontend had started deciding
 *   eligibility for itself.
 */
import { describe, expect, it } from 'vitest';

import {
  CATALOG_BADGES,
  CATALOG_BADGE_TIERS,
  catalogBadgesFor,
  isDeEmphasized,
  rankDeprecatedLast,
} from '../config/catalogBadges';
import { STATUS_TIERS } from '../config/statusTiers';
import type { CatalogEntry } from '../types';

function entry(over: Partial<CatalogEntry> = {}): CatalogEntry {
  return {
    docType: 'package',
    name: 'Broadcast Review',
    description: '',
    category: 'review',
    tags: [],
    kind: ['pipeline'],
    origin: 'external',
    tenantId: 'SYSTEM',
    publicationState: 'published',
    availabilityState: 'active',
    ...over,
  };
}

describe('badge vocabulary', () => {
  it('is closed at three', () => {
    expect([...CATALOG_BADGES]).toEqual(['imported', 'deprecated', 'region_restricted']);
  });

  it('maps every badge into the closed five-tier model', () => {
    for (const badge of CATALOG_BADGES) {
      expect(STATUS_TIERS).toContain(CATALOG_BADGE_TIERS[badge]);
    }
  });

  it('gives the three badges three different hues so two on one row resolve', () => {
    const tiers = CATALOG_BADGES.map((badge) => CATALOG_BADGE_TIERS[badge]);
    expect(new Set(tiers).size).toBe(tiers.length);
  });

  it('puts region restriction in the neutral tier, not a warning', () => {
    // Warning would read as "something is wrong with this entry". Nothing is.
    expect(CATALOG_BADGE_TIERS.region_restricted).toBe('neutral');
  });
});

describe('badges are read from server state', () => {
  it('carries no badge for an ordinary active entry', () => {
    expect(catalogBadgesFor(entry())).toEqual([]);
  });

  it('flags a deprecated publication state', () => {
    expect(catalogBadgesFor(entry({ publicationState: 'deprecated' }))).toEqual(['deprecated']);
  });

  it('flags the stored region_blocked availability state', () => {
    expect(catalogBadgesFor(entry({ availabilityState: 'region_blocked' }))).toEqual([
      'region_restricted',
    ]);
  });

  it('does NOT infer a region restriction from allowedRegions', () => {
    // The region gate lives in `domain/availability.py` and has exactly two
    // implementations. Comparing regions here would be a third.
    const withRegions = entry() as CatalogEntry & { allowedRegions: string[] };
    withRegions.allowedRegions = ['eu-west-1'];
    expect(catalogBadgesFor(withRegions)).toEqual([]);
  });

  it('renders both badges, in a fixed order, when an entry carries both', () => {
    expect(
      catalogBadgesFor(
        entry({ publicationState: 'deprecated', availabilityState: 'region_blocked' })
      )
    ).toEqual(['deprecated', 'region_restricted']);
  });

  it('treats an unanswered imported flag as absent rather than false', () => {
    expect(catalogBadgesFor(entry({ imported: undefined }))).toEqual([]);
    expect(catalogBadgesFor(entry({ imported: true }))).toEqual(['imported']);
  });
});

describe('row treatment', () => {
  it('de-emphasizes only deprecated entries', () => {
    expect(isDeEmphasized(entry({ publicationState: 'deprecated' }))).toBe(true);
    expect(isDeEmphasized(entry({ availabilityState: 'region_blocked' }))).toBe(false);
    expect(isDeEmphasized(entry())).toBe(false);
  });
});

describe('deprecated entries rank last', () => {
  it('demotes them without hiding any of them', () => {
    const a = entry({ name: 'a' });
    const dep = entry({ name: 'b', publicationState: 'deprecated' });
    const c = entry({ name: 'c' });

    const ranked = rankDeprecatedLast([a, dep, c]);

    expect(ranked.map((e) => e.name)).toEqual(['a', 'c', 'b']);
    expect(ranked).toHaveLength(3);
  });

  it("preserves the server's order within each group", () => {
    const rows = [
      entry({ name: 'z' }),
      entry({ name: 'a', publicationState: 'deprecated' }),
      entry({ name: 'm' }),
      entry({ name: 'b', publicationState: 'deprecated' }),
    ];
    expect(rankDeprecatedLast(rows).map((e) => e.name)).toEqual(['z', 'm', 'a', 'b']);
  });

  it('returns the same array when nothing is deprecated, so identity is stable', () => {
    const rows = [entry({ name: 'a' }), entry({ name: 'b' })];
    expect(rankDeprecatedLast(rows)).toBe(rows);
  });
});
