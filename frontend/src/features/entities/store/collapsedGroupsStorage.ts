/**
 * Remembered collapsed type groups on the entities list (per browser).
 *
 * The collapsed set lives in `entitiesStore`, which survives opening an entity and coming
 * back but not a reload. This module is the reload half: the set is written to
 * `localStorage` as a JSON array of type ids (a `Set` does not serialise) and read back
 * when the store is created.
 *
 * Only this one field is remembered. The rest of the store (filters, sort, view mode,
 * expanded sections) is deliberately per visit, as it was before.
 *
 * Both directions are total. Storage can be unavailable (private mode, a blocked
 * origin) or hold something that is not what was written (an old build, a hand edit),
 * and a list page must still open: a read falls back to "nothing collapsed" and a write
 * that fails is dropped. Ids are not checked against the current types: an id for a type
 * that is gone or not loaded yet matches no group and does nothing, and it stays so the
 * group is still collapsed if the type comes back.
 */

export const COLLAPSED_GROUPS_STORAGE = 'ml.entities.collapsedGroups';

/** The remembered collapsed ids; empty when nothing usable is stored. */
export function readCollapsedGroups(): Set<string> {
  try {
    const parsed: unknown = JSON.parse(window.localStorage.getItem(COLLAPSED_GROUPS_STORAGE) ?? '');
    if (!Array.isArray(parsed)) return new Set();
    return new Set(parsed.filter((id): id is string => typeof id === 'string' && id !== ''));
  } catch {
    return new Set();
  }
}

/** Remember `groups`. A storage failure (quota, blocked) is ignored: the page still works. */
export function writeCollapsedGroups(groups: ReadonlySet<string>): void {
  try {
    window.localStorage.setItem(COLLAPSED_GROUPS_STORAGE, JSON.stringify([...groups]));
  } catch {
    // Not remembered; the in-memory set still holds for this visit.
  }
}
