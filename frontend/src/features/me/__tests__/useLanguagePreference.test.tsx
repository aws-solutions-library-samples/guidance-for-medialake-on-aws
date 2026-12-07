/**
 * Language preference: switching saves it; signing in applies the saved one, without
 * discarding a local choice the backend never received.
 */

import { describe, it, expect, beforeEach, vi } from 'vitest';
import { act, renderHook, waitFor } from '@testing-library/react';
import { clearUnsynced, isUnsynced, markUnsynced } from '@/shared/utils/unsyncedPreference';
import type { MeSettings } from '../types/me.types';

const i18nState = { language: 'en' };
const mockChangeLanguage = vi.fn(async (lng: string) => {
  i18nState.language = lng;
});
const mockMutateAsync = vi.fn();
let mockUser: { id: string; tenantId: string } | null = { id: 'u-1', tenantId: 't-1' };
let mockSettings: Partial<MeSettings> | undefined;

vi.mock('@/i18n', async () => ({
  useI18n: () => ({ i18n: i18nState, changeLanguage: mockChangeLanguage }),
  isLanguageSupported: (code: string) => code === 'en' || code === 'fr',
  toSupportedLanguage: (await import('@/i18n/supportedLanguage')).toSupportedLanguage,
}));
vi.mock('@/features/auth/store/authStore', () => ({ useAuthUser: () => mockUser }));
vi.mock('../api/meHooks', () => ({
  useSettings: () => ({ data: mockSettings }),
  useUpdateSettings: () => ({ mutateAsync: mockMutateAsync }),
}));

import { useChangeLanguage, useLanguageSync } from '../hooks/useLanguagePreference';

function saved(language: 'en' | 'fr'): Partial<MeSettings> {
  return {
    localization: { language, timezone: null },
    savedNamespaces: ['localization'],
  };
}

beforeEach(() => {
  i18nState.language = 'en';
  mockChangeLanguage.mockClear();
  mockMutateAsync.mockReset().mockResolvedValue({});
  mockUser = { id: 'u-1', tenantId: 't-1' };
  mockSettings = undefined;
  clearUnsynced('language');
});

describe('useChangeLanguage', () => {
  it('applies the language and saves it as the preference', async () => {
    const { result } = renderHook(() => useChangeLanguage());
    await act(() => result.current('fr'));
    expect(mockChangeLanguage).toHaveBeenCalledWith('fr');
    await waitFor(() =>
      expect(mockMutateAsync).toHaveBeenCalledWith({ localization: { language: 'fr' } })
    );
    await waitFor(() => expect(isUnsynced('language')).toBe(false));
  });

  it('keeps the change marked unsynced when saving fails', async () => {
    mockMutateAsync.mockRejectedValueOnce(new Error('down'));
    const { result } = renderHook(() => useChangeLanguage());
    await act(() => result.current('fr'));
    await waitFor(() => expect(mockMutateAsync).toHaveBeenCalled());
    expect(isUnsynced('language')).toBe(true);
  });

  it('only switches locally when signed out', async () => {
    mockUser = null;
    const { result } = renderHook(() => useChangeLanguage());
    await act(() => result.current('fr'));
    expect(mockChangeLanguage).toHaveBeenCalledWith('fr');
    expect(mockMutateAsync).not.toHaveBeenCalled();
  });
});

describe('useLanguageSync', () => {
  it('applies the saved language on sign-in', async () => {
    mockSettings = saved('fr');
    renderHook(() => useLanguageSync());
    await waitFor(() => expect(mockChangeLanguage).toHaveBeenCalledWith('fr'));
    expect(mockMutateAsync).not.toHaveBeenCalled();
  });

  it('does nothing when the saved language is already active', async () => {
    mockSettings = saved('en');
    renderHook(() => useLanguageSync());
    await act(async () => {});
    expect(mockChangeLanguage).not.toHaveBeenCalled();
    expect(mockMutateAsync).not.toHaveBeenCalled();
  });

  it('uploads the current language when the user never saved one', async () => {
    i18nState.language = 'fr';
    mockSettings = {
      localization: { language: 'en', timezone: null },
      savedNamespaces: [],
    };
    renderHook(() => useLanguageSync());
    await waitFor(() =>
      expect(mockMutateAsync).toHaveBeenCalledWith({ localization: { language: 'fr' } })
    );
    expect(mockChangeLanguage).not.toHaveBeenCalled();
  });

  it('pushes an unsynced local change instead of applying the older saved one', async () => {
    i18nState.language = 'fr';
    markUnsynced('language');
    mockSettings = saved('en');
    renderHook(() => useLanguageSync());
    await waitFor(() =>
      expect(mockMutateAsync).toHaveBeenCalledWith({ localization: { language: 'fr' } })
    );
    expect(mockChangeLanguage).not.toHaveBeenCalled();
  });

  it('reconciles once per tenant', async () => {
    mockSettings = saved('fr');
    const { rerender } = renderHook(() => useLanguageSync());
    await waitFor(() => expect(mockChangeLanguage).toHaveBeenCalledTimes(1));
    i18nState.language = 'en'; // user switches back locally; must not be re-overridden
    rerender();
    await act(async () => {});
    expect(mockChangeLanguage).toHaveBeenCalledTimes(1);

    mockUser = { id: 'u-1', tenantId: 't-2' };
    rerender();
    await waitFor(() => expect(mockChangeLanguage).toHaveBeenCalledTimes(2));
  });
});
