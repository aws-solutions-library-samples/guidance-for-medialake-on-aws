import { useSpace } from '@/features/spaces/context';
import {
  useSpacePreference as useStoredPreference,
  useSpacePreferences as useStoredPreferences,
} from '@/features/spaces/preferences';

/**
 * One stored preference of the active Space. The hook binds the Space's own id, so a call
 * through it never names another Space. The server scopes items to the tenant and the user,
 * not to the Space: a Space that calls `api` directly can still reach another Space's items
 * of the same user. The binding keeps honest code honest; it is not a boundary.
 */
export function useSpacePreference<T>(key: string) {
  return useStoredPreference<T>(useSpace().id, key);
}

/** The active Space's preferences whose key starts with `prefix`, all pages. */
export function useSpacePreferences<T>(prefix = '') {
  return useStoredPreferences<T>(useSpace().id, prefix);
}
