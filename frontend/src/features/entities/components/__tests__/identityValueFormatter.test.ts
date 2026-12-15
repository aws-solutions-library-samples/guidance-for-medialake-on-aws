/**
 * The card's value formatter: raw identity enums in, friendly labels out.
 *
 * The three identity fields are stored as CONTRACT values (`human_person`,
 * `unverified`) because that is what the API exchanges — so a card that renders a
 * Presentation Block column verbatim shows `human_person` to a reader. These tests
 * pin the translation and, more importantly, the three ways it must NOT overreach.
 */

import { describe, expect, it } from 'vitest';
import { entityColumnValueFormatter } from '../identity-labels';

/** A stand-in for `t`: returns a readable label for keys it knows, the key otherwise. */
const CATALOG: Record<string, string> = {
  'IDENTITY.KIND.HUMAN_PERSON': 'Person',
  'IDENTITY.KIND.UNKNOWN_RECURRING_IDENTITY': 'Unidentified',
  'IDENTITY.VERIFICATION.UNVERIFIED': 'Unverified',
  'IDENTITY.VERIFICATION.HUMAN_CONFIRMED': 'Confirmed',
  'IDENTITY.LIFECYCLE.DRAFT': 'Draft',
};
const translate = (key: string) => CATALOG[key] ?? key;
const format = entityColumnValueFormatter(translate);

describe('translating the identity vocabularies', () => {
  it('turns a raw identity kind into its friendly label', () => {
    expect(format('identityKind', 'human_person')).toBe('Person');
    expect(format('identityKind', 'unknown_recurring_identity')).toBe('Unidentified');
  });

  it('turns a raw verification state into its friendly label', () => {
    expect(format('verificationState', 'unverified')).toBe('Unverified');
    expect(format('verificationState', 'human_confirmed')).toBe('Confirmed');
  });

  it('turns a raw lifecycle state into its friendly label', () => {
    expect(format('lifecycleState', 'draft')).toBe('Draft');
  });

  it('reads a DOTTED binding by its last segment, like the column label does', () => {
    // `namespace.field` is a legal binding, and the label already reduces to the last
    // segment — the value must resolve the same way or a namespaced person type would
    // show raw enums while a flat one showed labels.
    expect(format('sch-person.identityKind', 'human_person')).toBe('Person');
  });
});

describe('what it deliberately does NOT translate', () => {
  it('passes through a field that is not an identity vocabulary', () => {
    // A tenant's own `status` is not the platform's `lifecycleState`, and translating it
    // as if it were would put "Draft" against a value that never meant that.
    expect(format('status', 'draft')).toBe('draft');
    expect(format('name', 'Ada Lovelace')).toBe('Ada Lovelace');
    expect(format('country', 'human_person')).toBe('human_person');
  });

  it('returns the RAW value when the catalog has no label for it', () => {
    // A backend that adds a vocabulary member before the frontend ships its label is a
    // real sequence; `IDENTITY.KIND.SOMETHING_NEW` on a card is worse than `something_new`.
    expect(format('identityKind', 'something_new')).toBe('something_new');
  });

  it('leaves an already-joined multi-value column alone', () => {
    // `aliases` arrives joined by COLUMN_LIST_SEPARATOR. Joined free text is not an enum.
    expect(format('aliases', 'Ada, A. Lovelace')).toBe('Ada, A. Lovelace');
  });
});
