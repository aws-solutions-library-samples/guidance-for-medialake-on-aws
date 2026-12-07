/**
 * "This preference changed on this device and the backend has not confirmed it."
 *
 * Appearance, language and time zone follow one rule: the backend is the source of truth once
 * the user is signed in, and localStorage is the copy used before sign-in (the login
 * page) and between page loads. Pulling from the backend on sign-in would silently
 * undo a change the user made while a save was still failing, so a change is marked
 * unsynced when it is made and cleared only when the backend accepts it. While the
 * mark is set, sign-in pushes the local value instead of pulling.
 *
 * Kept in its own localStorage key (not inside a store's persisted state) so it
 * survives a reload in which the store has not hydrated yet.
 */

const PREFIX = 'mlake-unsynced:';

export type SyncedPreference = 'appearance' | 'language' | 'timeZone';

export function markUnsynced(name: SyncedPreference): void {
  try {
    localStorage.setItem(PREFIX + name, '1');
  } catch {
    // Storage unavailable (private mode quota): nothing to remember, nothing to lose.
  }
}

export function clearUnsynced(name: SyncedPreference): void {
  try {
    localStorage.removeItem(PREFIX + name);
  } catch {
    // See markUnsynced.
  }
}

export function isUnsynced(name: SyncedPreference): boolean {
  try {
    return localStorage.getItem(PREFIX + name) === '1';
  } catch {
    return false;
  }
}
