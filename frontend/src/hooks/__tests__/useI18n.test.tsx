/**
 * `currentLanguage` must be a supported code even when detection keeps the
 * browser's region, or the language pickers (which compare against
 * `supportedLanguages`) select nothing.
 */
import { afterEach, describe, expect, it } from 'vitest';
import { act, renderHook } from '@testing-library/react';
import i18n from '@/i18n/i18n';
import { useI18n } from '../useI18n';

describe('useI18n currentLanguage', () => {
  afterEach(async () => {
    await act(() => i18n.changeLanguage('en'));
  });

  it('reports the supported code for a regional detection', async () => {
    await act(() => i18n.changeLanguage('en-US'));
    const { result } = renderHook(() => useI18n());
    expect(i18n.language).toBe('en-US');
    expect(result.current.currentLanguage).toBe('en');
  });

  it('reports French for a regional French detection', async () => {
    await act(() => i18n.changeLanguage('fr-CA'));
    const { result } = renderHook(() => useI18n());
    expect(result.current.currentLanguage).toBe('fr');
  });
});

describe('<html lang>', () => {
  afterEach(async () => {
    await act(() => i18n.changeLanguage('en'));
  });

  it('follows a language set outside the hook (detection on page load)', async () => {
    document.documentElement.lang = 'en';
    await act(() => i18n.changeLanguage('fr'));
    expect(document.documentElement.lang).toBe('fr');
    expect(document.documentElement.dir).toBe('ltr');
  });

  it('follows a switch made through the hook', async () => {
    const { result } = renderHook(() => useI18n());
    await act(() => result.current.changeLanguage('fr'));
    expect(document.documentElement.lang).toBe('fr');
    await act(() => result.current.changeLanguage('en'));
    expect(document.documentElement.lang).toBe('en');
  });
});
