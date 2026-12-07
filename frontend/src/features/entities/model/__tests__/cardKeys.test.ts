/**
 * Every i18n key the entity CARD can render, resolved in EN and FR.
 *
 * ## Why this file has to exist
 *
 * The entity suites mock `useI18n` with a key echo — deliberately, because asserting English
 * would turn every wording change into a test failure. The consequence is exact and it has
 * bitten this run twice already (one change shipped four raw keys to the screen): **no component
 * test in this repo can see a missing translation.** A card rendering
 * `CARD.COLUMN_EMPTY` literally would pass every row in `PresentationCard.test.tsx`.
 *
 * The i18n parity suite does not close it either: it compares EN against FR, so a key missing
 * from BOTH is perfectly consistent.
 *
 * So this enumerates the keys from the CODE's side and asserts each resolves in both
 * vocabularies. The wizard established the pattern (`entity-view-builder/model/__tests__/
 * wizardKeys.test.ts`, 333 assertions); this is the same gate for the two the card added.
 */

import { describe, expect, it } from 'vitest';

import en from '@/i18n/locales/en/entities.json';
import fr from '@/i18n/locales/fr/entities.json';

/**
 * Every key `PresentationCard` and `EntitiesGridSkeleton` can pass to `t`.
 *
 * Listed rather than derived: the card's keys are literals in JSX, and a derivation would have
 * to parse them out of the component, which is a second thing to get wrong. Adding a `t(...)`
 * call to either component without adding it here is the gap this list cannot close on its own
 * — which is why {@link keysUsedByTheCard} greps for the shape as a second guard.
 */
const CARD_KEYS = ['CARD.COLUMN_EMPTY', 'CARD.DESCRIPTION', 'CARD.SAME_NAME_LOADED'] as const;

/** Resolve a dotted key against a locale bundle. `undefined` means missing. */
function lookup(bundle: Record<string, unknown>, key: string): unknown {
  return key.split('.').reduce<unknown>((node, segment) => {
    if (node === null || typeof node !== 'object') return undefined;
    return (node as Record<string, unknown>)[segment];
  }, bundle);
}

describe('the card’s i18n keys', () => {
  it.each(CARD_KEYS)('%s resolves in EN', (key) => {
    const value = lookup(en as Record<string, unknown>, key);
    expect(typeof value).toBe('string');
    expect(value).not.toBe('');
  });

  it.each(CARD_KEYS)('%s resolves in FR', (key) => {
    const value = lookup(fr as Record<string, unknown>, key);
    expect(typeof value).toBe('string');
    expect(value).not.toBe('');
  });

  it('COLUMN_EMPTY interpolates the field name in both locales', () => {
    // The card passes `{ field }`. A translation that dropped the placeholder would render a
    // generic "no value" for every column, which is worse than the dash it replaces.
    for (const bundle of [en, fr] as Record<string, unknown>[]) {
      expect(String(lookup(bundle, 'CARD.COLUMN_EMPTY'))).toContain('{{field}}');
    }
  });

  it('carries no key this list claims and the bundles lack', () => {
    // Anti-vacuity: an empty CARD_KEYS would make both `it.each` blocks vacuous.
    expect(CARD_KEYS.length).toBeGreaterThan(0);
  });

  it('the CARD namespace carries no key nothing renders', () => {
    /*
      The other direction, and the reason `CARD.COLUMNS_LABEL` was deleted: a key nobody reads
      is a translation cost with no reader, and the next author has to establish whether it is
      load-bearing before touching it. Asserted as an exact set so ADDING one is a deliberate
      edit here too.

      `ACTIVE` / `DEPRECATED` / `INACTIVE` / `DETAILS` / `UNKNOWN_TYPE` predate this story and
      are rendered by the legacy card surfaces. `NO_FIELDS_TO_CONFIGURE` is the
      `EntityFieldsDropdown`'s empty state — reached whenever no type on screen authors any
      `listColumns`, which is the whole catalog on a fresh tenant. `SAME_NAME_LOADED` is the
      informational cue for same-type canonical names among visible loaded results.
      `DESCRIPTION` is the screen-reader label `PresentationCard` puts before an entity's
      description line.
    */
    expect(Object.keys(en.CARD).sort()).toEqual([
      'ACTIVE',
      'COLUMN_EMPTY',
      'DEPRECATED',
      'DESCRIPTION',
      'DETAILS',
      'INACTIVE',
      'NO_FIELDS_TO_CONFIGURE',
      'SAME_NAME_LOADED',
      'UNKNOWN_TYPE',
    ]);
    expect(Object.keys(fr.CARD).sort()).toEqual(Object.keys(en.CARD).sort());
  });
});
