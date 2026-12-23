/**
 * The window's mode (`phone`, `compact`, `wide`), read from two media queries so CSS and this
 * hook can never disagree. Without `matchMedia` (a server render, a bare test) the window is
 * `wide`.
 */
import { useSyncExternalStore } from 'react';
import { COMPACT_MAX, PHONE_MAX, type ViewportMode } from './layoutPrefs';

const PHONE = `(max-width: ${PHONE_MAX}px)`;
const COMPACT = `(max-width: ${COMPACT_MAX}px)`;

function read(): ViewportMode {
  if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return 'wide';
  if (window.matchMedia(PHONE).matches) return 'phone';
  if (window.matchMedia(COMPACT).matches) return 'compact';
  return 'wide';
}

function subscribe(onChange: () => void): () => void {
  if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return () => {};
  const lists = [window.matchMedia(PHONE), window.matchMedia(COMPACT)];
  lists.forEach((list) => list.addEventListener('change', onChange));
  return () => lists.forEach((list) => list.removeEventListener('change', onChange));
}

export function useViewportMode(): ViewportMode {
  return useSyncExternalStore(subscribe, read, () => 'wide');
}
