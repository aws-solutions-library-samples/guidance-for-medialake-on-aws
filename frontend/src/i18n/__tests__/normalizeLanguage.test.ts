import { describe, expect, it, beforeEach } from 'vitest';
import LanguageDetector from 'i18next-browser-languagedetector';
import { normalizeLanguage } from '../normalizeLanguage';

describe('normalizeLanguage', () => {
  it.each([
    ['en-US@posix', 'en-US'],
    ['en_US.UTF-8', 'en-US'],
    ['fr_FR', 'fr-FR'],
    ['fr', 'fr'],
    ['en-us', 'en-US'],
  ])('%s → %s', (raw, expected) => {
    expect(normalizeLanguage(raw)).toBe(expected);
    // The result is always something Intl accepts.
    expect(() => new Intl.DateTimeFormat(normalizeLanguage(raw))).not.toThrow();
  });

  it.each(['C', 'POSIX', '', null, undefined, '@@@', 'not a tag!'])(
    '%s falls back to en',
    (raw) => {
      expect(normalizeLanguage(raw as string)).toBe('en');
    }
  );
});

describe('detector with normalizeLanguage', () => {
  beforeEach(() => localStorage.clear());

  it('heals a cached POSIX locale instead of handing it to Intl', () => {
    // The exact value a headless Chromium session cached, which crashed the asset page.
    localStorage.setItem('i18nextLng', 'en-US@posix');
    const detector = new LanguageDetector(null as never, {
      order: ['localStorage'],
      lookupLocalStorage: 'i18nextLng',
      convertDetectedLanguage: normalizeLanguage,
    });
    const detected = detector.detect();
    const first = Array.isArray(detected) ? detected[0] : detected;
    expect(first).toBe('en-US');
  });
});
