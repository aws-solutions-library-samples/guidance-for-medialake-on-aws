/**
 * Onboarding progress — read/write the per-user `onboarding` settings namespace.
 *
 * Every write is optimistic: the settings cache is patched immediately (so a
 * checklist tick or a finished tour updates the UI without waiting on the round
 * trip) and then PATCHed. The backend deep-merges keyed maps, so a patch only
 * ever names the one tour/checklist it changes.
 */

import { useMutation, useQueryClient } from '@tanstack/react-query';
import { api, meKeys, type ApiError } from '@/shared/api';
import type { ApiResponse } from '@/shared/api/types';
import { logger } from '@/utils/logger';
import { useSettings } from '@/features/me/api/meHooks';
import type {
  MeSettings,
  OnboardingChecklistState,
  OnboardingSampleData,
  OnboardingSettings,
  OnboardingTourProgress,
  UpdateSettingsRequest,
} from '@/features/me/types/me.types';

type OnboardingPatch = NonNullable<UpdateSettingsRequest['onboarding']>;

function isPlainObject(v: unknown): v is Record<string, unknown> {
  return typeof v === 'object' && v !== null && !Array.isArray(v);
}

/** Same semantics as the backend `_deep_merge`: objects merge, everything else replaces. */
export function deepMerge<T>(base: T, patch: unknown): T {
  if (!isPlainObject(base) || !isPlainObject(patch)) return patch as T;
  const out: Record<string, unknown> = { ...base };
  for (const [k, v] of Object.entries(patch)) {
    out[k] = isPlainObject(out[k]) && isPlainObject(v) ? deepMerge(out[k], v) : v;
  }
  return out as T;
}

const now = () => new Date().toISOString();

/** The onboarding namespace (undefined while settings load). */
export function useOnboardingSettings(): {
  onboarding: OnboardingSettings | undefined;
  isLoading: boolean;
} {
  const { data, isLoading } = useSettings();
  return { onboarding: data?.onboarding, isLoading };
}

/** Progress of one tour, or undefined if never started. */
export function useTourProgress(tourId: string): OnboardingTourProgress | undefined {
  return useOnboardingSettings().onboarding?.tours?.[tourId];
}

/**
 * All onboarding writes share one mutation scope, so they reach the server one at
 * a time. The settings PATCH is a read-modify-write of the user's whole settings
 * item (get, merge, put — no condition), so two PATCHes in flight together lose
 * one of them: "No thanks" on a tour offer writes `offered` and `tours` back to
 * back, and one would silently vanish on the next refetch.
 */
const ONBOARDING_WRITE_KEY = ['me', 'settings', 'onboarding-write'] as const;

/** Optimistic, serialized writers for the onboarding namespace. */
export function useOnboardingWriter() {
  const queryClient = useQueryClient();
  const settingsKey = meKeys.detail('settings');
  const { mutate } = useMutation<MeSettings, ApiError, OnboardingPatch>({
    mutationKey: ONBOARDING_WRITE_KEY,
    scope: { id: ONBOARDING_WRITE_KEY.join(':') },
    mutationFn: async (patch) => {
      const response = await api.patch<ApiResponse<MeSettings>>('me/settings', {
        onboarding: patch,
      });
      return response.data;
    },
    onSuccess: (updated) => {
      // Only the LAST queued write may replace the cache with the server's copy;
      // an earlier response predates the optimistic patches still queued behind it.
      if (queryClient.isMutating({ mutationKey: ONBOARDING_WRITE_KEY }) <= 1) {
        queryClient.setQueryData(settingsKey, updated);
      }
    },
    onError: (error) => {
      logger.error('[Onboarding] Progress write failed', {
        code: error.code,
        message: error.message,
      });
      // The optimistic cache now claims something the server does not have.
      void queryClient.invalidateQueries({ queryKey: settingsKey });
    },
  });

  const write = (patch: OnboardingPatch) => {
    queryClient.setQueryData<MeSettings>(settingsKey, (prev) =>
      prev ? { ...prev, onboarding: deepMerge(prev.onboarding, patch) } : prev
    );
    mutate(patch);
  };

  return {
    saveTour: (tourId: string, progress: Omit<OnboardingTourProgress, 'updatedAt'>) =>
      write({ tours: { [tourId]: { ...progress, updatedAt: now() } } }),
    saveChecklist: (checklistId: string, patch: Omit<OnboardingChecklistState, 'updatedAt'>) =>
      write({ checklists: { [checklistId]: { ...patch, updatedAt: now() } } }),
    tickManual: (checklistId: string, itemId: string, done: boolean) =>
      write({ checklists: { [checklistId]: { manual: { [itemId]: done }, updatedAt: now() } } }),
    saveSampleData: (sample: OnboardingSampleData | null) => write({ sampleData: sample }),
    markWelcomeSeen: () => write({ welcomeSeenAt: now() }),
    markOffered: (tourId: string) => write({ offered: { [tourId]: true } }),
    setPromptsDisabled: (disabled: boolean) => write({ promptsDisabled: disabled }),
  };
}
