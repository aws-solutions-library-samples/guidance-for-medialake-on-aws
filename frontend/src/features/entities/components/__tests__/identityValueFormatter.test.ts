/**
 * The card's value formatter: a column value drawn from the catalog format of its field.
 *
 * The identity fields are stored as CONTRACT values (`human_person`, `unverified`) because that
 * is what the API exchanges, so a card that drew a column verbatim would show `human_person`.
 * They read as words because the catalog names each enum value (`valueNames`, carried by the
 * entity type read), not because any rule knows the field's name. A field with no names, or no
 * format, is shown as stored.
 */

import { afterEach, describe, expect, it } from 'vitest';
import i18n from '@/i18n/i18n';
import { entityColumnValueFormatter } from '../identity-labels';

const format = entityColumnValueFormatter();

const IDENTITY_KIND = {
  type: 'enum',
  unit: null,
  valueNames: {
    human_person: { en: 'Person', fr: 'Personne' },
    unknown_recurring_identity: { en: 'Unidentified', fr: 'Non identifié' },
  },
} as const;

afterEach(async () => {
  await i18n.changeLanguage('en');
});

describe('drawing an enum value by its catalog name', () => {
  it('draws the English name for an English reader', () => {
    expect(format('identityKind', 'human_person', IDENTITY_KIND)).toBe('Person');
    expect(format('identityKind', 'unknown_recurring_identity', IDENTITY_KIND)).toBe(
      'Unidentified'
    );
  });

  it('draws the French name for a French reader', async () => {
    await i18n.changeLanguage('fr');
    expect(format('identityKind', 'human_person', IDENTITY_KIND)).toBe('Personne');
  });

  it('falls back to English, then to the stored value', async () => {
    await i18n.changeLanguage('fr');
    const englishOnly = { type: 'enum', valueNames: { draft: { en: 'Draft' } } } as const;
    expect(format('lifecycleState', 'draft', englishOnly)).toBe('Draft');
    expect(format('lifecycleState', 'something_new', englishOnly)).toBe('something_new');
  });

  it('works for any enum field, not only the identity ones', () => {
    const mood = { type: 'enum', valueNames: { calm: { en: 'Calm and quiet' } } } as const;
    expect(format('mood', 'calm', mood)).toBe('Calm and quiet');
    expect(format('notes.mood', 'calm', mood)).toBe('Calm and quiet');
  });

  it('draws the same stored value under a field with no names as stored', () => {
    // A tenant's own `identityKind` with no names is not given the platform's words.
    expect(format('identityKind', 'human_person', { type: 'enum' })).toBe('human_person');
    expect(format('identityKind', 'human_person')).toBe('human_person');
  });

  it('leaves an already-joined multi-value column alone', () => {
    // `aliases` arrives joined by COLUMN_LIST_SEPARATOR. Joined free text is not an enum value.
    expect(format('aliases', 'Ada, A. Lovelace')).toBe('Ada, A. Lovelace');
    expect(format('aliases', 'Ada, A. Lovelace', { type: 'string' })).toBe('Ada, A. Lovelace');
  });
});

describe('formatting a typed field from its catalog format', () => {
  it('reads a bytes field as a size whatever it is called', () => {
    expect(format('weight', '612000000', { type: 'integer', unit: 'bytes' })).toBe('583.65 MB');
    expect(format('notes.weight', '612000000', { type: 'integer', unit: 'bytes' })).toBe(
      '583.65 MB'
    );
  });

  it('groups a number with no unit and shows a string field as written', () => {
    expect(format('bitrate', '8000000', { type: 'number', unit: null })).toBe('8,000,000');
    expect(format('code', '00123', { type: 'string', unit: null })).toBe('00123');
  });

  it('shows a field with no catalog format as written', () => {
    expect(format('weight', '612000000')).toBe('612000000');
  });
});
