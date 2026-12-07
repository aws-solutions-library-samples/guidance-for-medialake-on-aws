/**
 * Positioning for canvas overlays that are PORTALLED out of the React Flow
 * viewport.
 *
 * Why portal at all: inside the viewport, a floating card cannot be made to sit
 * on top reliably.
 *
 *   - Each `.react-flow__node` is its own stacking context, so a card rendered
 *     inside one is painted under the NEXT node in the DOM whatever z-index it
 *     asks for — which is why a port card disappeared behind a neighbouring node.
 *   - `.react-flow__edgelabel-renderer` is rendered BEFORE `NodeRenderer` and
 *     neither carries a z-index, so every edge label — and any card drawn in one
 *     — paints under every node.
 *   - The viewport has a `transform`, which makes it the containing block for
 *     `position: fixed`, so `fixed` would not escape either.
 *
 * So the callers portal to `document.body` and position from SCREEN coordinates,
 * which is what these helpers produce. Both take the same anchor shape, so a
 * card anchored to a DOM row and one anchored to a point on an edge share one
 * set of flip rules rather than each inventing its own.
 */

import type { CSSProperties } from 'react';

/** A screen-space box to hang an overlay off. Matches `DOMRect`'s edge fields. */
export interface OverlayAnchor {
  top: number;
  bottom: number;
  left: number;
  right: number;
}

/** Where the overlay goes relative to the anchor. */
export type OverlayPlacement = 'left' | 'right' | 'above';

/** Gap between the anchor and the card, in px. Small: these track the pointer. */
const GAP = 10;

/** Keep the card off the window edge by this much when it has to be nudged. */
const MARGIN = 8;

/**
 * Below this fraction of the window height an overlay grows DOWNWARD from the
 * anchor; at or past it, it is pinned by its bottom edge instead. A port card
 * can be ~350px tall with a long field list, so anchoring a low port by its top
 * runs the list off the screen.
 */
const FLIP_AT = 0.55;

/** Screen-space anchor for a DOM element. */
export function anchorOf(element: Element): OverlayAnchor {
  const { top, bottom, left, right } = element.getBoundingClientRect();
  return { top, bottom, left, right };
}

/** Screen-space anchor for a single point — a zero-size box. */
export function anchorAtPoint(x: number, y: number): OverlayAnchor {
  return { top: y, bottom: y, left: x, right: x };
}

/**
 * Anchor a row to the EDGE of the box containing it: vertical extent from the
 * row, horizontal from the container.
 *
 * For a port row that is the difference between a card starting beside the label
 * — covering the handle the user is about to drag from — and one that clears the
 * node. Falls back to the row if the container is not found, so a renamed class
 * degrades to slightly worse placement rather than to no card.
 */
export function anchorRowIn(row: Element, containerSelector: string): OverlayAnchor {
  const rowRect = row.getBoundingClientRect();
  const container = row.closest(containerSelector)?.getBoundingClientRect();
  if (!container) return anchorOf(row);
  return { top: rowRect.top, bottom: rowRect.bottom, left: container.left, right: container.right };
}

/**
 * Absolute-position style for a portalled overlay.
 *
 * Returns `position: fixed` values in screen coordinates; pair it with a portal
 * to `document.body`, never with a parent inside the viewport.
 */
export function overlayStyle(anchor: OverlayAnchor, placement: OverlayPlacement): CSSProperties {
  const viewportHeight = typeof window === 'undefined' ? 0 : window.innerHeight;
  const viewportWidth = typeof window === 'undefined' ? 0 : window.innerWidth;

  if (placement === 'above') {
    // Centred on the anchor and sitting above it — the edge card, which points
    // at a line rather than a row. Falls below when there is no room above.
    const roomAbove = anchor.top > viewportHeight * 0.3;
    return {
      position: 'fixed',
      left: (anchor.left + anchor.right) / 2,
      transform: 'translateX(-50%)',
      ...(roomAbove
        ? { bottom: Math.max(MARGIN, viewportHeight - anchor.top + GAP) }
        : { top: Math.max(MARGIN, anchor.bottom + GAP) }),
      maxHeight: `calc(100vh - ${MARGIN * 2}px)`,
    };
  }

  const pinToBottom = anchor.top > viewportHeight * FLIP_AT;
  const horizontal =
    placement === 'left'
      ? { right: Math.max(MARGIN, viewportWidth - anchor.left + GAP) }
      : { left: Math.max(MARGIN, anchor.right + GAP) };

  return {
    position: 'fixed',
    ...horizontal,
    ...(pinToBottom
      ? { bottom: Math.max(MARGIN, viewportHeight - anchor.bottom - GAP) }
      : { top: Math.max(MARGIN, anchor.top - GAP) }),
    maxHeight: `calc(100vh - ${MARGIN * 2}px)`,
  };
}
