import { useBooleanFlagValue } from '@openfeature/react-sdk';
import { releaseFlagDefault, type ReleaseFlagKey } from './catalog';

/**
 * Read one release flag as it is now: the way a screen asks whether a feature is on. A flag
 * that swaps whole screens reads it once per page load instead (`useLatchedReleaseFlag`), so a
 * flip never changes the screen under someone's work.
 *
 * The fallback is the catalog default, never a value from the call site, so a slow or
 * failed flag load shows the same thing everywhere and a flag has one default.
 */
export function useReleaseFlag(key: ReleaseFlagKey): boolean {
  return useBooleanFlagValue(key, releaseFlagDefault(key));
}
