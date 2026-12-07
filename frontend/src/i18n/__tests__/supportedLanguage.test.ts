import { describe, expect, it } from 'vitest';
import { supportedLanguages } from '../index';
import { SUPPORTED_LANGUAGE_CODES, toSupportedLanguage } from '../supportedLanguage';

describe('toSupportedLanguage', () => {
  it('keeps a supported code as it is', () => {
    expect(toSupportedLanguage('en')).toBe('en');
    expect(toSupportedLanguage('fr')).toBe('fr');
  });

  it('drops the region a browser detects', () => {
    expect(toSupportedLanguage('en-US')).toBe('en');
    expect(toSupportedLanguage('fr-CA')).toBe('fr');
    expect(toSupportedLanguage('FR-fr')).toBe('fr');
  });

  it('falls back to English for anything else', () => {
    expect(toSupportedLanguage('de-DE')).toBe('en');
    expect(toSupportedLanguage('')).toBe('en');
    expect(toSupportedLanguage(undefined)).toBe('en');
    expect(toSupportedLanguage(null)).toBe('en');
  });

  it('knows the same languages as supportedLanguages', () => {
    expect([...SUPPORTED_LANGUAGE_CODES].sort()).toEqual(
      supportedLanguages.map((lang) => lang.code).sort()
    );
  });
});
