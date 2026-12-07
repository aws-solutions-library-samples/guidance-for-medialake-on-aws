/**
 * Tests for theme-sync module — backend sync with exponential backoff.
 */

import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { syncThemePreferences, fetchThemePreferences, _resetRetryState } from '../theme-sync';
import type { UserThemePreference } from '@/config/theme-types';
import { clearUnsynced, isUnsynced } from '@/shared/utils/unsyncedPreference';

// Mocks

vi.mock('@/shared/api', async (importOriginal) => ({
  ApiError: (await importOriginal<typeof import('@/shared/api')>()).ApiError,
  api: {
    patch: vi.fn(),
    get: vi.fn(),
  },
  isApiClientInitialized: vi.fn(() => true),
}));

vi.mock('@/utils/logger', () => ({
  logger: {
    debug: vi.fn(),
    info: vi.fn(),
    warn: vi.fn(),
    error: vi.fn(),
  },
}));

import { api, ApiError, isApiClientInitialized } from '@/shared/api';

const mockApi = api as unknown as {
  patch: ReturnType<typeof vi.fn>;
  get: ReturnType<typeof vi.fn>;
};
const mockIsInitialized = isApiClientInitialized as unknown as ReturnType<typeof vi.fn>;

const SAMPLE_PREFS: UserThemePreference = {
  activeThemeId: 'neon',
  colorMode: 'dark',
  reduceEffects: false,
  updatedAt: '2025-01-15T10:00:00.000Z',
};

// Tests

describe('theme-sync', () => {
  beforeEach(() => {
    vi.useFakeTimers();
    _resetRetryState();
    clearUnsynced('appearance');
    mockApi.patch.mockReset();
    mockApi.get.mockReset();
    mockIsInitialized.mockReturnValue(true);
  });

  afterEach(() => {
    _resetRetryState();
    vi.useRealTimers();
  });

  describe('syncThemePreferences', () => {
    it('PATCHes preferences to the backend on success', async () => {
      mockApi.patch.mockResolvedValueOnce(undefined);

      await syncThemePreferences(SAMPLE_PREFS);

      expect(mockApi.patch).toHaveBeenCalledWith('me/settings', {
        appearance: {
          theme: SAMPLE_PREFS.activeThemeId,
          mode: SAMPLE_PREFS.colorMode,
          reduceEffects: SAMPLE_PREFS.reduceEffects,
        },
      });
    });

    it('skips sync when API client is not initialized', async () => {
      mockIsInitialized.mockReturnValue(false);

      await syncThemePreferences(SAMPLE_PREFS);

      expect(mockApi.patch).not.toHaveBeenCalled();
    });

    it.each([400, 401, 403])(
      'does not retry a %s refusal, and keeps the change unsynced',
      async (status) => {
        mockApi.patch.mockRejectedValueOnce(
          new ApiError({ status, error: { code: 'REFUSED', message: 'no' } } as never)
        );
        await syncThemePreferences(SAMPLE_PREFS);
        await vi.advanceTimersByTimeAsync(120_000);
        expect(mockApi.patch).toHaveBeenCalledTimes(1);
        expect(isUnsynced('appearance')).toBe(true);
      }
    );

    it('retries a server error', async () => {
      mockApi.patch.mockRejectedValueOnce(
        new ApiError({ status: 503, error: { code: 'UNAVAILABLE', message: 'x' } } as never)
      );
      mockApi.patch.mockResolvedValueOnce(undefined);
      await syncThemePreferences(SAMPLE_PREFS);
      await vi.advanceTimersByTimeAsync(2_000);
      expect(mockApi.patch).toHaveBeenCalledTimes(2);
    });

    it('retries with exponential backoff on failure (2s, 4s)', async () => {
      // First call fails
      mockApi.patch.mockRejectedValueOnce(new Error('Network error'));

      await syncThemePreferences(SAMPLE_PREFS);
      expect(mockApi.patch).toHaveBeenCalledTimes(1);

      // Second call also fails — scheduled at 2s
      mockApi.patch.mockRejectedValueOnce(new Error('Network error'));
      await vi.advanceTimersByTimeAsync(2_000);
      expect(mockApi.patch).toHaveBeenCalledTimes(2);

      // Third call succeeds — scheduled at 4s
      mockApi.patch.mockResolvedValueOnce(undefined);
      await vi.advanceTimersByTimeAsync(4_000);
      expect(mockApi.patch).toHaveBeenCalledTimes(3);
    });

    it('does not retry early: the second retry waits 4s, not 2s', async () => {
      // Every attempt fails. Each retry used to re-enter syncThemePreferences, which
      // reset the delay, so a broken backend was hit every 2 s indefinitely.
      mockApi.patch.mockRejectedValue(new Error('down'));

      await syncThemePreferences(SAMPLE_PREFS); // attempt 1, retry in 2s
      await vi.advanceTimersByTimeAsync(2_000); // attempt 2, retry in 4s
      expect(mockApi.patch).toHaveBeenCalledTimes(2);

      await vi.advanceTimersByTimeAsync(3_999);
      expect(mockApi.patch).toHaveBeenCalledTimes(2);

      await vi.advanceTimersByTimeAsync(1); // attempt 3, retry in 8s
      expect(mockApi.patch).toHaveBeenCalledTimes(3);

      await vi.advanceTimersByTimeAsync(7_999);
      expect(mockApi.patch).toHaveBeenCalledTimes(3);
    });

    it('cancels pending retry when a new sync is requested', async () => {
      // First call fails — schedules retry at 2s
      mockApi.patch.mockRejectedValueOnce(new Error('fail'));
      await syncThemePreferences(SAMPLE_PREFS);
      expect(mockApi.patch).toHaveBeenCalledTimes(1);

      // New sync before retry fires — should cancel old retry
      const newPrefs: UserThemePreference = {
        ...SAMPLE_PREFS,
        activeThemeId: 'minimal',
      };
      mockApi.patch.mockResolvedValueOnce(undefined);
      await syncThemePreferences(newPrefs);

      // The second call should have been made immediately with new prefs
      expect(mockApi.patch).toHaveBeenCalledTimes(2);
      expect(mockApi.patch).toHaveBeenLastCalledWith('me/settings', {
        appearance: {
          theme: newPrefs.activeThemeId,
          mode: newPrefs.colorMode,
          reduceEffects: newPrefs.reduceEffects,
        },
      });

      // Advance past old retry time — should NOT fire again
      await vi.advanceTimersByTimeAsync(3_000);
      expect(mockApi.patch).toHaveBeenCalledTimes(2);
    });

    it('caps retry delay at 60s', async () => {
      // Fail 6 times, then succeed on the 7th (at 60s capped delay)
      for (let i = 0; i < 6; i++) {
        mockApi.patch.mockRejectedValueOnce(new Error('fail'));
      }
      mockApi.patch.mockResolvedValueOnce(undefined);

      await syncThemePreferences(SAMPLE_PREFS); // call 1 (fails)
      // Delays: 2s, 4s, 8s, 16s, 32s, 60s (capped)
      await vi.advanceTimersByTimeAsync(2_000); // call 2 (fails)
      await vi.advanceTimersByTimeAsync(4_000); // call 3 (fails)
      await vi.advanceTimersByTimeAsync(8_000); // call 4 (fails)
      await vi.advanceTimersByTimeAsync(16_000); // call 5 (fails)
      await vi.advanceTimersByTimeAsync(32_000); // call 6 (fails)
      await vi.advanceTimersByTimeAsync(60_000); // call 7 (succeeds, capped at 60s)

      expect(mockApi.patch).toHaveBeenCalledTimes(7);
    });
  });

  describe('marks a change unsynced until the backend accepts it', () => {
    it('clears the mark on success', async () => {
      mockApi.patch.mockResolvedValueOnce(undefined);
      await syncThemePreferences(SAMPLE_PREFS);
      expect(isUnsynced('appearance')).toBe(false);
    });

    it('keeps the mark while the save is failing', async () => {
      mockApi.patch.mockRejectedValueOnce(new Error('down'));
      await syncThemePreferences(SAMPLE_PREFS);
      expect(isUnsynced('appearance')).toBe(true);
    });
  });

  describe('fetchThemePreferences', () => {
    it('returns the saved preferences', async () => {
      mockApi.get.mockResolvedValueOnce({
        data: {
          appearance: { theme: 'neon', tier: 'builtin', mode: 'dark', reduceEffects: true },
          savedNamespaces: ['appearance'],
        },
      });

      const result = await fetchThemePreferences();

      expect(result).toEqual({
        status: 'saved',
        prefs: {
          activeThemeId: 'neon',
          activeTier: 'builtin',
          colorMode: 'dark',
          reduceEffects: true,
        },
      });
      expect(mockApi.get).toHaveBeenCalledWith('me/settings?namespace=appearance');
    });

    it('reports a user who never saved a theme as unsaved, not as the defaults', async () => {
      mockApi.get.mockResolvedValueOnce({
        data: { appearance: { theme: 'slate', mode: 'dark' }, savedNamespaces: [] },
      });
      expect(await fetchThemePreferences()).toEqual({ status: 'unsaved' });
    });

    it('is unavailable when the API client is not initialized', async () => {
      mockIsInitialized.mockReturnValue(false);
      expect(await fetchThemePreferences()).toEqual({ status: 'unavailable' });
      expect(mockApi.get).not.toHaveBeenCalled();
    });

    it('is unavailable on a network error', async () => {
      mockApi.get.mockRejectedValueOnce(new Error('Network error'));
      expect(await fetchThemePreferences()).toEqual({ status: 'unavailable' });
    });
  });
});
