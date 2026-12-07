/**
 * AppScrollContext — exposes the app's candidate scroll container element.
 *
 * Virtualizers use AppLayout's `<main>` directly. Intersection observers first
 * verify that the candidate is actually constrained and overflowing; when it
 * expands with the document, the browser viewport is the real clipping root.
 *
 * Detached usage (Storybook, tests) gets null; consumers fall back to walking
 * `getScrollParent()` and finally to the viewport.
 */

import { createContext, useContext } from 'react';

const AppScrollContext = createContext<HTMLElement | null>(null);

export const AppScrollProvider = AppScrollContext.Provider;

/** The app's scroll container, or null when rendered outside AppLayout. */
export function useAppScrollElement(): HTMLElement | null {
  return useContext(AppScrollContext);
}

/**
 * Fallback for detached rendering: first ancestor that can scroll
 * vertically. Returns null at the document root (callers may then use
 * document.scrollingElement).
 */
export function getScrollParent(node: HTMLElement | null): HTMLElement | null {
  let current = node?.parentElement ?? null;
  while (current) {
    const { overflowY } = window.getComputedStyle(current);
    if (overflowY === 'auto' || overflowY === 'scroll' || overflowY === 'overlay') {
      return current;
    }
    current = current.parentElement;
  }
  return null;
}

/**
 * Choose an observer root only when the candidate is an actual constrained
 * scroller. AppLayout's `<main>` can expand with the document at some shell
 * sizes, growing taller than the viewport; using that full-height element as
 * the root makes every descendant intersect and defeats lazy loading. In that
 * layout the browser viewport (`null`) is the real clipping boundary.
 *
 * Judged by the candidate's rendered height against the viewport, not by
 * `scrollHeight > clientHeight`: a constrained scroller with short content and
 * a laid-out-but-unmeasured one (jsdom) both report no overflow, yet both are
 * the right root — only an element taller than the viewport cannot be.
 */
export function getIntersectionRoot(
  appScrollElement: HTMLElement | null,
  node: HTMLElement | null
): HTMLElement | null {
  const candidate = appScrollElement ?? getScrollParent(node);
  if (!candidate) return null;
  return candidate.getBoundingClientRect().height > window.innerHeight ? null : candidate;
}
