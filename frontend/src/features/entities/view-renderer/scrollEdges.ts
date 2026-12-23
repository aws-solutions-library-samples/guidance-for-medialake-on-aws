/**
 * Which edges of a horizontally scrolling row still have content past them.
 *
 * The jump bar scrolls sideways when its chips do not fit (a phone). Without a cue the
 * last chip is just cut off, and nothing says the row moves. The cue is an edge fade on
 * each side that has more to show, and no fade on a side that does not: a fade on an edge
 * with nothing past it would hide a label that is fully in view.
 *
 * The fade is a CSS mask, which only changes opacity. It carries no colour, so every
 * theme and mode shows it correctly and it needs no token. Nothing animates, so reduced
 * motion has nothing to respect. Scrolling, focus order and the accessible names are
 * untouched: the mask is paint only.
 *
 * Overflow is read from the element (`scrollLeft`, `scrollWidth`, `clientWidth`) on scroll
 * and on resize, because CSS alone cannot say "only when it overflows" in every supported
 * browser.
 */

import { useEffect, useState, type CSSProperties, type RefObject } from 'react';

export interface ScrollEdges {
  /** Content is hidden past the start edge (the row has been scrolled away from its start). */
  start: boolean;
  /** Content is hidden past the end edge. */
  end: boolean;
}

export const NO_SCROLL_EDGES: ScrollEdges = { start: false, end: false };

/** Width of the fade. Wide enough to read as a fade, narrow enough not to cover a label. */
export const EDGE_FADE_PX = 28;

/** Sub-pixel scroll positions must not flip a cue on: tolerate this much. */
const EDGE_TOLERANCE_PX = 1;

/** The edges with hidden content, from an element's scroll metrics. */
export function scrollEdgesOf(metrics: {
  scrollLeft: number;
  scrollWidth: number;
  clientWidth: number;
}): ScrollEdges {
  const hidden = metrics.scrollWidth - metrics.clientWidth;
  if (hidden <= EDGE_TOLERANCE_PX) return NO_SCROLL_EDGES;
  // `scrollLeft` is negative in a right-to-left row: its magnitude is the distance from the start.
  const fromStart = Math.abs(metrics.scrollLeft);
  return {
    start: fromStart > EDGE_TOLERANCE_PX,
    end: hidden - fromStart > EDGE_TOLERANCE_PX,
  };
}

/**
 * The inline mask for the edges, or `undefined` when neither has hidden content.
 *
 * `scrollEdgesOf` reports start and end logically, so a right-to-left page swaps them
 * onto the physical sides here.
 */
export function edgeFadeStyle(edges: ScrollEdges, rtl = false): CSSProperties | undefined {
  if (!edges.start && !edges.end) return undefined;
  const leftHidden = rtl ? edges.end : edges.start;
  const rightHidden = rtl ? edges.start : edges.end;
  const left = leftHidden ? `transparent 0, black ${EDGE_FADE_PX}px` : 'black 0';
  const right = rightHidden
    ? `black calc(100% - ${EDGE_FADE_PX}px), transparent 100%`
    : 'black 100%';
  const mask = `linear-gradient(to right, ${left}, ${right})`;
  return { maskImage: mask, WebkitMaskImage: mask };
}

/**
 * Track the hidden-content edges of the scrolling element.
 *
 * `ref` names the element, or an ancestor of it when `selector` is given (a primitive that
 * does not forward its own ref, such as the toolbar the jump bar is built on).
 */
export function useScrollEdges(ref: RefObject<HTMLElement | null>, selector?: string): ScrollEdges {
  const [edges, setEdges] = useState<ScrollEdges>(NO_SCROLL_EDGES);

  useEffect(() => {
    const root = ref.current;
    const element = selector ? root?.querySelector<HTMLElement>(selector) : root;
    if (!element) return undefined;
    const measure = () => {
      const next = scrollEdgesOf(element);
      setEdges((previous) =>
        previous.start === next.start && previous.end === next.end ? previous : next
      );
    };
    measure();
    element.addEventListener('scroll', measure, { passive: true });
    const observer = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(measure);
    observer?.observe(element);
    // The chips are the row's content: a label or count change resizes them, not the row.
    for (const child of Array.from(element.children)) observer?.observe(child);
    return () => {
      element.removeEventListener('scroll', measure);
      observer?.disconnect();
    };
  }, [ref, selector]);

  return edges;
}
