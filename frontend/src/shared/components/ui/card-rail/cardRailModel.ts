/**
 * `cardRailModel` — the rail's geometry and looping arithmetic, as pure functions.
 *
 * ## Why this is a separate module
 *
 * jsdom implements no scroll layout at all: `scrollLeft` is always 0, `scrollWidth`
 * equals `clientWidth`, and `Element.prototype.scrollBy` / `scrollTo` do not exist.
 * A component test therefore cannot observe whether the rail scrolled to the right
 * place — only that it asked to. So every decision the rail makes about *where* to
 * scroll lives here, taking measurements as plain numbers and returning plain
 * numbers, and is unit-tested directly. `CardRail` is left holding only the parts
 * that genuinely need a DOM: reading the measurements, calling `scrollBy`, and the
 * timer.
 *
 * This mirrors how the repo tests other geometry and state machines as pure models
 * (`playbackClockModel`, `metadata-edit-model`, `segment-nav`).
 */

/**
 * How much of the visible width one arrow press or auto-advance travels.
 *
 * Deliberately under 1.0. At exactly one viewport the card that was flush against
 * the right edge lands flush against the left, so nothing visible carries over and
 * the movement reads as a page swap rather than a scroll. Leaving ~12% behind keeps
 * a sliver of the previous card on screen, which is the cue that the rail is a
 * continuous strip and that scrolling back is possible.
 */
export const RAIL_PAGE_FRACTION = 0.88;

/**
 * Auto-advance interval.
 *
 * These are text cards, so the dwell has to cover reading a name, two lines of
 * description and a chip row — but only for ONE card's worth of new content per
 * page in practice, since a page turn keeps most of the row on screen. Six seconds
 * is the tuned value; it started at nine, which read as sluggish against cards this
 * compact. The floor to respect is comprehension, not a round number: fast enough
 * that content moves out from under a pointer heading for it is the failure mode,
 * and the pause control plus hover-suspend are what make the tuning safe to do at
 * all.
 */
export const DEFAULT_AUTO_ADVANCE_MS = 6_000;

/**
 * How long the rail must be quiet before it counts as settled.
 *
 * Loop correction has to happen when scrolling STOPS, never during: shifting
 * `scrollLeft` mid-gesture fights momentum scrolling and reads as the rail
 * snatching itself away. The platform event for this is `scrollend`, which this
 * repo uses nowhere and which only reached Safari recently, so settling is
 * detected by debouncing `scroll` instead. 120ms is long enough to outlast the
 * gaps between events in a flick and short enough that the correction is invisible.
 */
export const RAIL_SETTLE_MS = 120;

/** Tolerance for "is the rail at an edge", in px. */
const EDGE_EPSILON = 2;

/** Distance one arrow press or auto-advance should travel, in px. */
export function pageDelta(clientWidth: number, fraction: number = RAIL_PAGE_FRACTION): number {
  if (!Number.isFinite(clientWidth) || clientWidth <= 0) return 0;
  return Math.max(1, Math.round(clientWidth * fraction));
}

/**
 * Where the real (non-clone) items sit within the scrollable content.
 *
 * `leadWidth` is the total width of the cloned prefix, so it is also the
 * `scrollLeft` at which the first real card is flush left. `realWidth` is the
 * width of the real run, which is exactly the distance one loop is worth.
 */
export interface LoopGeometry {
  leadWidth: number;
  realWidth: number;
}

/**
 * Extra cloned cards beyond the viewport's own worth.
 *
 * One is enough, and it is not decoration: it makes the correction threshold
 * *strictly* reachable rather than exactly reachable, which matters because
 * `scrollLeft` lands on snap points and a threshold sitting precisely at
 * `maxScroll` can be missed by a pixel of rounding.
 */
export const RAIL_CLONE_MARGIN = 1;

/**
 * How many cards to clone onto each end, given the measured viewport.
 *
 * ## The invariant this exists to hold
 *
 * Correction fires when the first trailing clone reaches the left edge, at
 * `scrollLeft >= leadWidth + realWidth`. But the browser clamps `scrollLeft` to
 * `scrollWidth - clientWidth`, and `scrollWidth` is `leadWidth + realWidth +
 * trailWidth`, so the threshold is reachable only when:
 *
 * ```
 * leadWidth + realWidth + trailWidth - clientWidth  >=  leadWidth + realWidth
 *                                      trailWidth   >=  clientWidth
 * ```
 *
 * **The cloned run has to be at least one viewport wide.** Cloning "one page" of
 * cards is NOT enough, and that was a real bug: a rail cloning 4 × 304px = 1216px
 * into a 1452px viewport scrolled to its end 252px short of the threshold and simply
 * stopped, so it never looped. It looked correct on a narrow window — where the
 * viewport happens to be smaller than the clone run — which is exactly how it
 * survived review.
 *
 * Returns the count needed for the viewport, never below `minimum`. The caller
 * still has to check {@link shouldLoop}: if the list is shorter than this, no amount
 * of cloning can cover a viewport without showing the same card twice on screen,
 * and the honest answer is to stop looping rather than to fake it.
 */
export function cloneCountForViewport(
  clientWidth: number,
  slotPitch: number,
  minimum: number
): number {
  if (!Number.isFinite(clientWidth) || !Number.isFinite(slotPitch) || slotPitch <= 0) {
    return minimum;
  }
  const needed = Math.ceil(clientWidth / slotPitch) + RAIL_CLONE_MARGIN;
  return Math.max(minimum, needed);
}

/**
 * Whether the seam can actually be reached, given the measured runs.
 *
 * Exported for the test that pins the invariant, and cheap enough to assert in a
 * dev build if this ever regresses again.
 */
export function seamIsReachable(trailWidth: number, clientWidth: number): boolean {
  return trailWidth >= clientWidth;
}

/**
 * The corrected `scrollLeft`, or `null` when the rail is already on real content.
 *
 * Called only once scrolling has settled. Shifting by exactly `realWidth` lands on
 * the real card that the clone under the pointer was a copy of, so the visual
 * result is that nothing moved — which is the entire illusion. Because every card
 * in a rail is the same width, that shift also preserves snap alignment; a rail
 * with variable-width children would need to snap-correct afterwards.
 */
export function loopCorrection(scrollLeft: number, geometry: LoopGeometry): number | null {
  const { leadWidth, realWidth } = geometry;
  if (!Number.isFinite(scrollLeft) || !Number.isFinite(leadWidth)) return null;
  // A zero-width real run means the rail has not been measured yet (or has no
  // items). Correcting against it would send `scrollLeft` nowhere, repeatedly.
  if (!Number.isFinite(realWidth) || realWidth <= 0) return null;

  // Scrolled left of the real run: the visible cards are the cloned tail, whose
  // originals live one loop to the right.
  if (scrollLeft < leadWidth) return scrollLeft + realWidth;
  // Reached the cloned head, whose originals live one loop to the left. `>=`, not
  // `>`: at exactly this offset the first clone is already flush left.
  if (scrollLeft >= leadWidth + realWidth) return scrollLeft - realWidth;
  return null;
}

/** Whether a non-looping rail has run out of travel in either direction. */
export function edgeState(
  scrollLeft: number,
  scrollWidth: number,
  clientWidth: number
): { atStart: boolean; atEnd: boolean } {
  const maxScroll = Math.max(0, scrollWidth - clientWidth);
  return {
    atStart: scrollLeft <= EDGE_EPSILON,
    // A rail with no overflow is at both edges at once, which is what disables
    // both arrows — correct, and the reason this is not written as `!atStart`.
    atEnd: scrollLeft >= maxScroll - EDGE_EPSILON,
  };
}

/**
 * Whether looping is worth doing for this many items.
 *
 * Below the clone count there is not a full page to clone, so a "loop" would show
 * the same cards twice inside one viewport — visibly a duplication bug rather than
 * continuity. Those rails scroll normally and let their arrows disable at the ends.
 */
export function shouldLoop(itemCount: number, cloneCount: number): boolean {
  return itemCount > cloneCount && cloneCount > 0;
}

/** One rendered position in the rail: a real item, or a clone standing in for one. */
export interface RailSlot<T> {
  /** React key. Clones cannot reuse the real item's key. */
  key: string;
  item: T;
  /**
   * Which run this position belongs to. The rail measures the loop from the first
   * `real` and first `trail` slot, so the kind is part of the model rather than
   * something the renderer re-derives from indices.
   */
  kind: 'lead' | 'real' | 'trail';
}

/** Whether a slot is a clone — hidden from assistive tech and the tab order. */
export function isClone<T>(slot: RailSlot<T>): boolean {
  return slot.kind !== 'real';
}

/**
 * Lay out the rail as `[cloned tail] [real items] [cloned head]`.
 *
 * The prefix is the LAST `cloneCount` items, so scrolling left off the first card
 * reveals the end of the list; the suffix is the first `cloneCount`, so scrolling
 * right off the last reveals the beginning. One page's worth each side is enough,
 * because correction happens the moment the rail settles inside a clone run — it
 * can never travel two pages into one.
 *
 * Returns the plain item list when looping is not warranted, so the caller renders
 * one code path either way.
 */
export function buildLoopedItems<T>(
  items: readonly T[],
  keyOf: (item: T) => string,
  cloneCount: number
): RailSlot<T>[] {
  const real = items.map<RailSlot<T>>((item) => ({
    key: keyOf(item),
    item,
    kind: 'real',
  }));
  if (!shouldLoop(items.length, cloneCount)) return real;

  const span = Math.min(cloneCount, items.length);
  const lead = items.slice(items.length - span).map<RailSlot<T>>((item, index) => ({
    key: `clone-lead-${index}-${keyOf(item)}`,
    item,
    kind: 'lead',
  }));
  const trail = items.slice(0, span).map<RailSlot<T>>((item, index) => ({
    key: `clone-trail-${index}-${keyOf(item)}`,
    item,
    kind: 'trail',
  }));
  return [...lead, ...real, ...trail];
}
