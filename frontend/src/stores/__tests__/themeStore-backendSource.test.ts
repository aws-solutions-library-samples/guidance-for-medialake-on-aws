/**
 * Sign-in theme reconciliation: the backend is the source of truth, the local copy
 * is what signed-out pages use, and a local choice is never silently discarded.
 */

import { describe, it, expect, beforeEach, vi } from 'vitest';
import { act, renderHook } from '@testing-library/react';
import { useActiveThemeId, useColorMode, useThemeActions } from '../themeStore';
import { fetchThemePreferences, syncThemePreferences } from '../theme-sync';
import { clearUnsynced, markUnsynced } from '@/shared/utils/unsyncedPreference';

vi.mock('@/shared/components/ui/primitives', () => ({
  toast: { info: vi.fn(), success: vi.fn(), error: vi.fn(), warning: vi.fn() },
}));

vi.mock('../theme-sync', () => ({
  syncThemePreferences: vi.fn(),
  fetchThemePreferences: vi.fn(),
}));

const mockFetch = vi.mocked(fetchThemePreferences);
const mockSync = vi.mocked(syncThemePreferences);

function setLocal(theme: 'slate' | 'aurora', mode: 'dark' | 'light') {
  const { result } = renderHook(() => useThemeActions());
  act(() => {
    result.current.selectBuiltInTheme(theme);
    result.current.setColorMode(mode);
  });
  mockSync.mockClear();
  clearUnsynced('appearance');
}

async function signIn() {
  const { result } = renderHook(() => useThemeActions());
  await act(async () => {
    await result.current.loadFromBackend();
  });
}

function current() {
  return {
    theme: renderHook(() => useActiveThemeId()).result.current,
    mode: renderHook(() => useColorMode()).result.current,
  };
}

describe('loadFromBackend', () => {
  beforeEach(() => {
    mockFetch.mockReset();
    mockSync.mockReset();
    clearUnsynced('appearance');
  });

  it("applies the backend's saved theme over the local copy", async () => {
    setLocal('slate', 'dark');
    mockFetch.mockResolvedValueOnce({
      status: 'saved',
      prefs: { activeThemeId: 'aurora', colorMode: 'light', reduceEffects: false },
    });

    await signIn();

    expect(current()).toEqual({ theme: 'aurora', mode: 'light' });
    expect(mockSync).not.toHaveBeenCalled();
  });

  it('uploads the local theme when the user never saved one', async () => {
    setLocal('aurora', 'light');
    mockFetch.mockResolvedValueOnce({ status: 'unsaved' });

    await signIn();

    expect(current()).toEqual({ theme: 'aurora', mode: 'light' });
    expect(mockSync).toHaveBeenCalledWith(
      expect.objectContaining({ activeThemeId: 'aurora', colorMode: 'light' })
    );
  });

  it('pushes a change the backend never confirmed instead of pulling over it', async () => {
    setLocal('aurora', 'light');
    markUnsynced('appearance');

    await signIn();

    expect(mockFetch).not.toHaveBeenCalled();
    expect(current()).toEqual({ theme: 'aurora', mode: 'light' });
    expect(mockSync).toHaveBeenCalledWith(expect.objectContaining({ activeThemeId: 'aurora' }));
  });

  it('keeps the local theme when the backend cannot be reached', async () => {
    setLocal('aurora', 'dark');
    mockFetch.mockResolvedValueOnce({ status: 'unavailable' });

    await signIn();

    expect(current()).toEqual({ theme: 'aurora', mode: 'dark' });
    expect(mockSync).not.toHaveBeenCalled();
  });
});
