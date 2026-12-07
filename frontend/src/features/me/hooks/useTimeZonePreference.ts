/**
 * The time zone the UI shows times in: switching it, and reconciling it with the
 * backend. Same rules as the language (`useLanguagePreference.ts`): the saved
 * `localization.timezone` is the source of truth once signed in, the localStorage
 * copy (`shared/utils/timeZone.ts`) is what a reload starts with, an unsynced local
 * change is pushed rather than overwritten, and a user who never saved localization
 * settings has their local choice uploaded. `null` means the device's zone.
 */

import { useCallback, useEffect, useRef } from 'react';
import { useAuthUser } from '@/features/auth/store/authStore';
import { clearUnsynced, isUnsynced, markUnsynced } from '@/shared/utils/unsyncedPreference';
import { isValidTimeZone, preferredTimeZone, setPreferredTimeZone } from '@/shared/utils/timeZone';
import { logger } from '@/utils/logger';
import { useSettings, useUpdateSettings } from '../api/meHooks';

function useSaveTimeZone() {
  const { mutateAsync } = useUpdateSettings();
  return useCallback(
    async (timezone: string | null) => {
      markUnsynced('timeZone');
      try {
        await mutateAsync({ localization: { timezone } });
        clearUnsynced('timeZone');
      } catch (error) {
        logger.warn('[TimeZone] Saving the time zone preference failed', {
          error: error instanceof Error ? error.message : String(error),
        });
      }
    },
    [mutateAsync]
  );
}

/** Show times in `zone` now (`null` = the device's), and save it when signed in. */
export function useChangeTimeZone() {
  const user = useAuthUser();
  const saveTimeZone = useSaveTimeZone();
  const signedInWithTenant = Boolean(user?.tenantId?.trim());

  return useCallback(
    (zone: string | null) => {
      setPreferredTimeZone(zone);
      if (signedInWithTenant) void saveTimeZone(preferredTimeZone());
    },
    [saveTimeZone, signedInWithTenant]
  );
}

/** Apply the saved time zone on sign-in. Mount once inside the signed-in layout. */
export function useTimeZoneSync(): void {
  const user = useAuthUser();
  const tenantId = user?.tenantId?.trim() ?? '';
  const { data: settings } = useSettings({ enabled: Boolean(user?.id && tenantId) });
  const saveTimeZone = useSaveTimeZone();
  const reconciledFor = useRef<string | null>(null);

  useEffect(() => {
    if (!settings || !user?.id || !tenantId) return;
    const key = `${user.id}:${tenantId}`;
    if (reconciledFor.current === key) return;
    reconciledFor.current = key;

    const local = preferredTimeZone();
    if (isUnsynced('timeZone')) {
      void saveTimeZone(local);
      return;
    }
    if (settings.savedNamespaces?.includes('localization')) {
      const saved = settings.localization?.timezone ?? null;
      setPreferredTimeZone(isValidTimeZone(saved) ? saved : null);
      return;
    }
    // Nothing saved: keep the local choice, and upload it if there is one.
    if (local) void saveTimeZone(local);
  }, [settings, user?.id, tenantId, saveTimeZone]);
}
