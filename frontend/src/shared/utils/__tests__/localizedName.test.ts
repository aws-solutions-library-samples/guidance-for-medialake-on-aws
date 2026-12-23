import { afterEach, describe, expect, it } from 'vitest';
import i18n from '@/i18n/i18n';
import { formatFieldValue } from '../fieldValue';
import { pickLocalized, readValueNames } from '../localizedName';

describe('pickLocalized', () => {
  const names = { en: 'Person', fr: 'Personne' };

  it('picks the user’s language, then English, then the fallback', () => {
    expect(pickLocalized(names, 'fr', 'x')).toBe('Personne');
    expect(pickLocalized(names, 'de', 'x')).toBe('Person');
    expect(pickLocalized({ fr: 'Personne' }, 'de', 'human_person')).toBe('human_person');
    expect(pickLocalized(undefined, 'fr', 'human_person')).toBe('human_person');
  });

  it('tries a regional language, then its base language', () => {
    expect(pickLocalized(names, 'fr-CA', 'x')).toBe('Personne');
    expect(pickLocalized({ 'fr-CA': 'Personne (CA)', fr: 'Personne' }, 'fr-CA', 'x')).toBe(
      'Personne (CA)'
    );
  });

  it('skips a blank text', () => {
    expect(pickLocalized({ fr: '  ', en: 'Person' }, 'fr', 'x')).toBe('Person');
  });
});

describe('readValueNames', () => {
  it('keeps the text maps and drops everything else', () => {
    expect(
      readValueNames({
        a: { en: 'A', fr: ' ' },
        b: 'nope',
        c: ['x'],
        d: { en: 3 },
        e: { fr: 'E' },
      })
    ).toEqual({ a: { en: 'A' }, e: { fr: 'E' } });
    expect(readValueNames(undefined)).toEqual({});
    expect(readValueNames([])).toEqual({});
  });
});

describe('an enum value drawn through the formatter', () => {
  afterEach(async () => {
    await i18n.changeLanguage('en');
  });
  const format = {
    type: 'enum',
    valueNames: { live: { en: 'In progress', fr: 'En cours' } },
  } as const;

  it('reads by language, and as stored when nothing names it', async () => {
    expect(formatFieldValue('live', format)).toBe('In progress');
    await i18n.changeLanguage('fr');
    expect(formatFieldValue('live', format)).toBe('En cours');
    expect(formatFieldValue('final', format)).toBe('final');
  });

  it('is not applied to a field that is not an enum', () => {
    expect(formatFieldValue('live', { type: 'string', valueNames: format.valueNames })).toBe(
      'live'
    );
  });
});
