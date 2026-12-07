/**
 * "Declining leaves the type on its resolved default with no nagging" — remembered for the
 * session, per entity type.
 *
 * ## Why not component state
 *
 * It was `useState` on `BuilderToolbar`, and that toolbar unmounts on every navigation. So a
 * decline survived exactly until the author visited the schema registry and came back, at
 * which point the next publish offered again — the nagging the AC forbids, arriving by the one
 * route the code comment claimed to have closed. Mount lifetime is not session lifetime.
 *
 * ## Why session storage and not local storage
 *
 * A decline is a "not now", not a preference. `localStorage` would mean an author who declined
 * once in March is never offered a page for that type again, on any machine, forever — and the
 * offer is the only surface that suggests a new type deserves one. `sessionStorage` matches the
 * scope of the sentence: for as long as I am working here, stop asking.
 *
 * ## Why every access is guarded
 *
 * `sessionStorage` throws in Safari private browsing and is absent in a non-DOM test
 * environment. A hand-off offer is a nicety; taking down the schema toolbar's publish path to
 * remember a dismissal would be absurd, so a failure degrades to "not declined" — the offer
 * appears, which is the same outcome as the very first publish.
 */

const KEY_PREFIX = 'medialake.entity-view-handoff-declined:';

/** Remember that the author dismissed the offer for this entity type. */
export function declineHandoff(entityTypeId: string): void {
  if (!entityTypeId) return;
  try {
    window.sessionStorage.setItem(`${KEY_PREFIX}${entityTypeId}`, '1');
  } catch {
    // Storage refused (private mode, quota, no DOM). The offer will appear again, which is
    // the pre-decline behaviour and not a defect worth a broken toolbar.
  }
}

/** Whether the author has already dismissed the offer for this entity type this session. */
export function handoffDeclined(entityTypeId: string): boolean {
  if (!entityTypeId) return false;
  try {
    return window.sessionStorage.getItem(`${KEY_PREFIX}${entityTypeId}`) !== null;
  } catch {
    return false;
  }
}

/** Forget every decline. Exported for tests, which must not leak one row into the next. */
export function resetHandoffDeclines(): void {
  try {
    const doomed: string[] = [];
    for (let index = 0; index < window.sessionStorage.length; index += 1) {
      const key = window.sessionStorage.key(index);
      if (key !== null && key.startsWith(KEY_PREFIX)) doomed.push(key);
    }
    for (const key of doomed) window.sessionStorage.removeItem(key);
  } catch {
    // Nothing to reset.
  }
}
