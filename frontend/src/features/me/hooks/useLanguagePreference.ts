/**
 * The user's UI language: switching it, and reconciling it with the backend.
 *
 * Same rule as the theme. Once signed in, the backend (`me/settings`, localization
 * namespace) is the source of truth; i18next's localStorage copy (`i18nextLng`) is
 * what the signed-out pages use and what the app starts in before settings load.
 * - Switching applies the language immediately, then saves it. Until the save is
 *   accepted the change is marked unsynced.
 * - On sign-in (and after a tenant switch, since settings are per tenant) the saved
 *   language is applied. An unsynced local change is pushed instead, and a user who
 *   never saved a language has their current one uploaded rather than reset to the
 *   default.
 */

import { useCallback, useEffect, useRef } from 'react';
import { useI18n, isLanguageSupported, toSupportedLanguage, type SupportedLanguage } from '@/i18n';
import { useAuthUser } from '@/features/auth/store/authStore';
import { clearUnsynced, isUnsynced, markUnsynced } from '@/shared/utils/unsyncedPreference';
import { logger } from '@/utils/logger';
import { useSettings, useUpdateSettings } from '../api/meHooks';

function useSaveLanguage() {
  const updateSettings = useUpdateSettings();
  const { mutateAsync } = updateSettings;
  return useCallback(
    async (language: SupportedLanguage) => {
      markUnsynced('language');
      try {
        await mutateAsync({ localization: { language } });
        clearUnsynced('language');
      } catch (error) {
        // The mark stays, so the next sign-in pushes this choice instead of
        // replacing it with the older saved one.
        logger.warn('[Language] Saving the language preference failed', {
          error: error instanceof Error ? error.message : String(error),
        });
      }
    },
    [mutateAsync]
  );
}

/** Switch the UI language now, and save it as the user's preference when signed in. */
export function useChangeLanguage() {
  const { changeLanguage } = useI18n();
  const user = useAuthUser();
  const saveLanguage = useSaveLanguage();
  const signedInWithTenant = Boolean(user?.tenantId?.trim());

  return useCallback(
    async (language: SupportedLanguage) => {
      await changeLanguage(language);
      // Settings are tenant-scoped; a signed-out or tenantless user has nowhere to
      // save to yet, and the localStorage copy is seeded upward at sign-in.
      if (signedInWithTenant) void saveLanguage(language);
    },
    [changeLanguage, saveLanguage, signedInWithTenant]
  );
}

/** Apply the saved language on sign-in. Mount once inside the signed-in layout. */
export function useLanguageSync(): void {
  const { i18n, changeLanguage } = useI18n();
  const user = useAuthUser();
  const tenantId = user?.tenantId?.trim() ?? '';
  const { data: settings } = useSettings({ enabled: Boolean(user?.id && tenantId) });
  const saveLanguage = useSaveLanguage();
  const reconciledFor = useRef<string | null>(null);

  useEffect(() => {
    if (!settings || !user?.id || !tenantId) return;
    const key = `${user.id}:${tenantId}`;
    if (reconciledFor.current === key) return;
    reconciledFor.current = key;

    const local = toSupportedLanguage(i18n.language);
    if (isUnsynced('language')) {
      void saveLanguage(local);
      return;
    }
    const saved = settings.savedNamespaces?.includes('localization')
      ? settings.localization?.language
      : undefined;
    if (saved && isLanguageSupported(saved)) {
      if (saved !== local) void changeLanguage(saved);
      return;
    }
    void saveLanguage(local);
  }, [settings, user?.id, tenantId, i18n.language, changeLanguage, saveLanguage]);
}
