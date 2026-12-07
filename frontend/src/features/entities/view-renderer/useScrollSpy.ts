/**
 * `useScrollSpy` — which group the reader is currently in.
 *
 * Net-new: no scrollspy and no `aria-current`-driven in-page navigation existed
 * anywhere in this repo before this story.
 *
 * ## It sets state. That is ALL it does.
 *
 * EXPERIENCE states the focus rule once: chip activation anchor-scrolls **and**
 * moves focus; **scrollspy NEVER moves focus** — it only updates `aria-current`.
 * So this hook never calls `focus()`, never calls `scrollIntoView()`, and never
 * navigates. A scroll that changed the reader's focus would rip the caret out of
 * whatever they were reading.
 *
 * ## Two behaviours that are easy to get wrong
 *
 * - **Top-biased `rootMargin`.** A negative top inset of the bar's height makes an
 *   anchor "activate" as it clears the sticky bar rather than as it slides under
 *   it; a large negative bottom inset means only the upper band of the viewport
 *   counts, so the active chip tracks what is being read, not what is merely
 *   on screen.
 * - **Keep the last active when nothing intersects.** Two widely-spaced bands can
 *   leave the observation strip empty mid-scroll. Blanking the active chip there
 *   would flicker the bar; the reader is still "in" the band they last passed.
 *
 * ## `revision`
 *
 * Anchors are resolved by id, and one class of anchor is not stable: a
 * single-section group's anchor lives on its section heading, which does not exist
 * while the section is still a skeleton (its placeholder carries the id in the
 * meantime, then the heading takes over). Bumping `revision` when a lazy section
 * mounts re-resolves the elements, which is also how the spy "re-syncs on settle".
 */

import { useEffect, useState } from 'react';
import { getScrollParent, useAppScrollElement } from '@/shared/components/layout/AppScrollContext';
import { JUMP_BAR_HEIGHT_PX, TOP_CHROME_HEIGHT_PX } from './anchors';

/**
 * Top inset = everything painted over the top of the scrollport: the host's fixed
 * top chrome PLUS the sticky bar, so an anchor activates as it clears both rather
 * than while it is still hidden behind them. On a reader's page `<main>` is the
 * scrollport and its padding box starts at y=0, inside `TopBar`'s band — see
 * `anchors.ts`.
 *
 * Bottom inset keeps only the upper band of the scroller in play, so the active
 * chip tracks what is being read rather than what is merely on screen.
 *
 * `topChromePx` is an argument for the same reason it is one in `layoutVarsStyle`: the
 * view builder's preview scrolls its own container under no app chrome. An
 * `IntersectionObserver` `rootMargin` cannot be a `var()`, so this is the one
 * top-chrome offset that has to be threaded rather than published as a property.
 */
export function scrollSpyRootMargin(topChromePx: number = TOP_CHROME_HEIGHT_PX): string {
  return `-${topChromePx + JUMP_BAR_HEIGHT_PX}px 0px -65% 0px`;
}

/**
 * The strip a READER's page observes. The preview derives its own from
 * {@link scrollSpyRootMargin} with a zero top chrome — it scrolls its own container under
 * no app chrome, so the reader's 80px inset would hold every chip inactive through the
 * first 80px of the page.
 */
export const SCROLL_SPY_ROOT_MARGIN = scrollSpyRootMargin();

export interface UseScrollSpyOptions {
  /** Bump to re-resolve the anchor elements. See the module doc. */
  revision?: number;
  /** Override the observation strip. Exists for tests; production uses the default. */
  rootMargin?: string;
}

/**
 * The id of the anchor the reader is currently in, or `null` when there is
 * nothing to track.
 *
 * @param anchorIds - anchor ids in document order.
 */
export function useScrollSpy(
  anchorIds: readonly string[],
  options: UseScrollSpyOptions = {}
): string | null {
  const { revision = 0, rootMargin = SCROLL_SPY_ROOT_MARGIN } = options;
  const appScrollElement = useAppScrollElement();
  const [activeId, setActiveId] = useState<string | null>(null);

  // A primitive dep, so a fresh array with the same contents does not re-observe.
  const anchorKey = anchorIds.join('\u0000');

  useEffect(() => {
    const ids = anchorKey === '' ? [] : anchorKey.split('\u0000');
    if (ids.length === 0) return;
    if (typeof IntersectionObserver === 'undefined') return;

    const elements = ids
      .map((id) => document.getElementById(id))
      .filter((element): element is HTMLElement => element !== null);
    if (elements.length === 0) return;

    const root = appScrollElement ?? getScrollParent(elements[0]);
    // Every anchor currently in the strip, with its last reported top. After the
    // initial delivery an observer reports only the targets whose state CHANGED, so
    // picking the topmost of one callback's entries lets an anchor that enters below
    // one still in the strip take the chip: a layout shift on load that grows the
    // strip over a lower anchor left the bar on that anchor at scroll 0, run to run.
    const intersecting = new Map<Element, number>();
    const observer = new IntersectionObserver(
      (entries) => {
        for (const entry of entries) {
          if (entry.isIntersecting) intersecting.set(entry.target, entry.boundingClientRect.top);
          else intersecting.delete(entry.target);
        }
        // Nothing in the strip: keep the last active. See the module doc.
        let topmost: Element | null = null;
        let topmostTop = Number.POSITIVE_INFINITY;
        for (const [target, top] of intersecting) {
          if (top < topmostTop) {
            topmost = target;
            topmostTop = top;
          }
        }
        if (topmost !== null && topmost.id !== '') setActiveId(topmost.id);
      },
      { root, rootMargin, threshold: 0 }
    );
    for (const element of elements) observer.observe(element);
    return () => observer.disconnect();
  }, [anchorKey, appScrollElement, revision, rootMargin]);

  // Derived, not stored: a definition change can retire the tracked anchor, and
  // the first chip is the honest default for "at the top, nothing passed yet".
  if (anchorIds.length === 0) return null;
  return activeId !== null && anchorIds.includes(activeId) ? activeId : anchorIds[0];
}
