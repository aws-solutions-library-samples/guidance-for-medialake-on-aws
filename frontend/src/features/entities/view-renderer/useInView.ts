/**
 * `useInView` — latch-once intersection detection for lazy section mounting.
 *
 * ## `rootMargin: '200px'` is the repo's established preload margin
 *
 * No spec states a numeric approach distance, so this reuses the precedent rather
 * than inventing one: `VideoRenderer` and `AudioRenderer` both defer a player
 * mount behind an identical `IntersectionObserver` at `rootMargin: '200px'` that
 * latches once and then `disconnect()`s. Those two copies are a dedupe candidate
 * — this hook is where they would land — but they are **deliberately not
 * refactored** here (out of scope; a media-card change has nothing to do with
 * entity views).
 *
 * ## The root is the app's inner scroller, not the viewport
 *
 * `AppLayout` scrolls `<main class="… overflow-y-auto">`, not the window, so an
 * observer with the default `root: null` measures against the wrong box and either
 * never fires or fires for everything at once. `useAppScrollElement()` is the
 * supported way to get that element; when it is `null` (detached rendering:
 * Storybook, tests) the hook walks `getScrollParent()`, and `null` from that too
 * is the documented viewport fallback.
 *
 * ## Under jsdom this never fires by itself
 *
 * `test/setup.ts` installs an `IntersectionObserver` whose `observe()` is a no-op
 * that never invokes the callback. That is correct for the rest of the suite, and
 * it means any test that needs `inView` to flip has to install a local mock that
 * captures the callback and drives it.
 */

import { useEffect, useState } from 'react';
import {
  getIntersectionRoot,
  useAppScrollElement,
} from '@/shared/components/layout/AppScrollContext';

/** The approach distance a section preloads at. See the module doc. */
export const IN_VIEW_ROOT_MARGIN = '200px';

export interface UseInViewOptions {
  /** Approach distance. Defaults to {@link IN_VIEW_ROOT_MARGIN}. */
  rootMargin?: string;
  /**
   * Whether to observe at all. `false` skips the observer entirely — used by
   * eagerly-rendered and imperatively-revealed sections, which have already
   * decided to mount and must not pay for an observer.
   */
  enabled?: boolean;
}

export interface UseInViewResult<T extends HTMLElement> {
  /** Attach to the element being watched. */
  ref: (node: T | null) => void;
  /** `true` once the element has approached the viewport. Never returns to `false`. */
  inView: boolean;
}

/**
 * Watch an element and latch `true` the first time it approaches the scroller.
 *
 * A callback ref (rather than `useRef`) so the effect re-runs when the node
 * actually attaches — the observed element is inside a conditional render, so a
 * mutable ref would frequently be `null` on the effect pass that matters.
 */
export function useInView<T extends HTMLElement = HTMLElement>(
  options: UseInViewOptions = {}
): UseInViewResult<T> {
  const { rootMargin = IN_VIEW_ROOT_MARGIN, enabled = true } = options;
  const appScrollElement = useAppScrollElement();
  const [node, setNode] = useState<T | null>(null);
  const [inView, setInView] = useState(false);

  // No IntersectionObserver in this environment: mounting everything is strictly
  // better than never rendering configured content. Derived during render rather
  // than latched in an effect, so nothing calls setState synchronously from one.
  const supportsObserver = typeof IntersectionObserver !== 'undefined';

  useEffect(() => {
    if (!enabled || inView || node === null || !supportsObserver) return;
    const root = getIntersectionRoot(appScrollElement, node);
    const observer = new IntersectionObserver(
      (entries) => {
        if (entries.some((entry) => entry.isIntersecting)) {
          setInView(true);
          observer.disconnect();
        }
      },
      { root, rootMargin }
    );
    observer.observe(node);
    return () => observer.disconnect();
  }, [appScrollElement, enabled, inView, node, rootMargin, supportsObserver]);

  return { ref: setNode, inView: inView || !supportsObserver };
}
