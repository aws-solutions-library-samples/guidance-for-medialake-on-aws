/**
 * The time zone the UI shows times in.
 *
 * `null` means the device's own zone, which is the default. A user can pick an IANA
 * zone instead (Profile → Quick settings); it is saved in the `localization`
 * settings namespace and applied on sign-in. The choice is also kept in
 * localStorage, so a reload shows times in the user's zone before settings load.
 *
 * The formatters in `format.ts` read it on every call. Changing it emits
 * `TIME_ZONE_CHANGED_EVENT` on i18next, which react-i18next is bound to
 * (`react.bindI18n` in `i18n/i18n.ts`), so every translated component re-renders
 * and shows its dates in the new zone, the same way a language change does.
 */

import i18n from '@/i18n/i18n';

const STORAGE_KEY = 'mlake-timezone';
export const TIME_ZONE_CHANGED_EVENT = 'timeZoneChanged';

export function isValidTimeZone(zone: unknown): zone is string {
  if (typeof zone !== 'string' || !zone) return false;
  try {
    new Intl.DateTimeFormat('en', { timeZone: zone });
    return true;
  } catch {
    return false;
  }
}

function readStored(): string | null {
  try {
    const stored = localStorage.getItem(STORAGE_KEY);
    return isValidTimeZone(stored) ? stored : null;
  } catch {
    return null;
  }
}

let preferred: string | null = readStored();

/** The zone the user chose, or `null` to follow the device. */
export function preferredTimeZone(): string | null {
  return preferred;
}

/** The device's own zone, e.g. `Europe/Paris`; empty when the runtime can't say. */
export function deviceTimeZone(): string {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone ?? '';
  } catch {
    return '';
  }
}

/** Use `zone` for every formatted time; `null` (or an unknown zone) means the device's. */
export function setPreferredTimeZone(zone: string | null): void {
  const next = isValidTimeZone(zone) ? zone : null;
  if (next === preferred) return;
  preferred = next;
  try {
    if (next) localStorage.setItem(STORAGE_KEY, next);
    else localStorage.removeItem(STORAGE_KEY);
  } catch {
    // Storage unavailable: the choice still applies for this page load.
  }
  i18n.emit(TIME_ZONE_CHANGED_EVENT, next);
}

/** Every IANA zone the runtime knows, for a picker. */
export function listTimeZones(): string[] {
  const intl = Intl as typeof Intl & { supportedValuesOf?: (key: 'timeZone') => string[] };
  try {
    const zones = intl.supportedValuesOf?.('timeZone');
    if (zones?.length) return zones.includes('UTC') ? zones : ['UTC', ...zones];
  } catch {
    // Fall through to the short list.
  }
  const device = deviceTimeZone();
  return device && device !== 'UTC' ? ['UTC', device] : ['UTC'];
}
