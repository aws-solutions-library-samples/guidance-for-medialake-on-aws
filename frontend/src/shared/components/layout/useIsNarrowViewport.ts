import { useSyncExternalStore } from 'react';

/**
 * Below Tailwind's `sm` breakpoint — the same line `TopBar` switches to its mobile layout
 * on (`max-sm:`). On a phone the open lane (compact rail + rule + lane = 156px) plus the
 * page's own padding left well under two thirds of a 393px screen for content, so there the
 * lane starts COLLAPSED and folds away again after a pick. It is still one tap away: the
 * section's rail item toggles it, exactly as on desktop.
 */
export const NARROW_VIEWPORT_QUERY = '(max-width: 639px)';

function narrowQuery(): MediaQueryList | null {
  if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return null;
  try {
    return window.matchMedia(NARROW_VIEWPORT_QUERY);
  } catch {
    return null;
  }
}

function subscribeNarrow(onChange: () => void): () => void {
  const mql = narrowQuery();
  if (!mql || typeof mql.addEventListener !== 'function') return () => {};
  mql.addEventListener('change', onChange);
  return () => mql.removeEventListener('change', onChange);
}

const getNarrowSnapshot = () => narrowQuery()?.matches ?? false;

/** Whether the viewport is phone-width. A missing `matchMedia` reads as "not narrow". */
export function useIsNarrowViewport(): boolean {
  return useSyncExternalStore(subscribeNarrow, getNarrowSnapshot, () => false);
}
