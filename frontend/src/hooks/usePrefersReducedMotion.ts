/**
 * `usePrefersReducedMotion` — the JS half of the reduced-motion contract.
 *
 * ## Why CSS is not enough
 *
 * `index.css` already forces `scroll-behavior: auto` under
 * `@media (prefers-reduced-motion: reduce)`. That covers CSS-initiated scrolling
 * and nothing else: `element.scrollIntoView({ behavior: 'smooth' })` passes the
 * behaviour as a **JS argument**, which no stylesheet can override. So without
 * reading the preference in JS, a reduced-motion user still gets a smooth
 * programmatic scroll from every jump chip — and EXPERIENCE → Reduced motion
 * requires "anchor scroll falls back to instant".
 *
 * Follows `useResponsiveLayout`'s `matchMedia` + `addEventListener('change')`
 * pattern, with the absence guard that pattern lacks (jsdom-shaped environments
 * and older engines can omit `matchMedia` entirely; a missing API must degrade to
 * "no preference", never throw during render).
 *
 * Lived in `features/entities/view-renderer/` until a second, unrelated consumer
 * arrived: `CardRail`'s arrow buttons and auto-advance both scroll programmatically,
 * which is the same "CSS cannot override a JS `behavior` argument" problem the hook
 * was written for. Two features needing it is what the old promotion note was
 * waiting for, so it moved here rather than being imported across feature lines.
 * `view-renderer`'s barrel still re-exports both names, so its own consumers are
 * unaffected.
 *
 * **Note for tests:** `test/setup.ts` mocks `matchMedia` with `matches: false`
 * always, so reduced motion is OFF under test unless a suite overrides the mock.
 */

import { useSyncExternalStore } from 'react';

const REDUCED_MOTION_QUERY = '(prefers-reduced-motion: reduce)';

/** The media query, or `null` when the environment cannot answer. */
function query(): MediaQueryList | null {
  if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return null;
  try {
    return window.matchMedia(REDUCED_MOTION_QUERY);
  } catch {
    return null;
  }
}

/**
 * Module-scope so the subscription identity is stable across renders.
 *
 * `useSyncExternalStore` rather than `useState` + `useEffect`: a media query IS an
 * external store, the snapshot is re-read on every render (so a preference that
 * changed between the first render and the subscription is picked up without a
 * synchronous setState in an effect — which the react-hooks rules forbid), and the
 * snapshot is a boolean, so the "cache your snapshot" requirement is satisfied by
 * value equality.
 */
function subscribe(onStoreChange: () => void): () => void {
  const mediaQuery = query();
  if (!mediaQuery) return () => {};
  if (typeof mediaQuery.addEventListener === 'function') {
    mediaQuery.addEventListener('change', onStoreChange);
    return () => mediaQuery.removeEventListener('change', onStoreChange);
  }
  // Legacy Safari surface, kept because the guard costs one branch.
  mediaQuery.addListener?.(onStoreChange);
  return () => mediaQuery.removeListener?.(onStoreChange);
}

function getSnapshot(): boolean {
  return query()?.matches ?? false;
}

/** SSR / no-DOM snapshot: no preference is the safe default. */
function getServerSnapshot(): boolean {
  return false;
}

/** Whether the user has asked for reduced motion. */
export function usePrefersReducedMotion(): boolean {
  return useSyncExternalStore(subscribe, getSnapshot, getServerSnapshot);
}

/**
 * The `scrollIntoView` behaviour to use: instant under reduced motion.
 *
 * Spelled as a literal union rather than the DOM `ScrollBehavior` type — that name
 * is a TypeScript type with no runtime binding, and this file is linted with
 * browser globals, so `no-undef` reports it.
 */
export function scrollBehaviorFor(prefersReducedMotion: boolean): 'auto' | 'smooth' {
  return prefersReducedMotion ? 'auto' : 'smooth';
}
