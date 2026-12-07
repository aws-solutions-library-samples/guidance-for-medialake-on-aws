/**
 * useMenuScroller — shared scrolling behaviour for navigation menus.
 *
 * Every navigation surface that stacks items vertically inside a fixed-height
 * column has the same failure mode: on a short viewport the column is taller
 * than the space it is given and the overflow is simply unreachable. That hit
 * the tenant (Settings) and platform secondary lanes first, because they carry
 * the most items, but it is a property of the shape rather than of those two
 * menus. Any menu built this way — the primary icon rail, a secondary lane, the
 * settings panel, a future third level — should scroll, so the behaviour lives
 * here instead of being re-solved per menu.
 *
 * Most callers should use the `MenuScroller` component
 * (`@/shared/components/layout`), which applies {@link MENU_SCROLLER_CLASS} and
 * calls this hook for them. Reach for the hook directly only when the menu must
 * own its own element.
 */

import { useEffect } from 'react';

/**
 * The scroll behaviour + themed scrollbar shared by every navigation menu.
 *
 * - Vertical scrolling, with horizontal overflow clipped. Menus slide in on the
 *   X axis, so a horizontal scrollbar would be an artifact of the animation.
 * - `overscroll-contain`, so wheel momentum stops at the menu rather than
 *   scrolling the page behind it.
 * - The `scrollbar-rail` hairline scrollbar (see `index.css`), tinted from the
 *   live theme tokens so it stays coordinated in every theme and colour mode.
 *   Rails are 56–76px wide, which a stock scrollbar would visibly eat into.
 */
export const MENU_SCROLLER_CLASS =
  'overflow-y-auto overflow-x-hidden overscroll-contain scrollbar-rail';

/**
 * How long to wait before re-checking the active item, in ms. Menus animate
 * their width (and shrink their labels) on open, which moves rows around after
 * the first measurement; this re-runs once the transition has settled.
 */
const SETTLE_MS = 400;

/**
 * Bring the `aria-current="page"` item into view, centred, when the menu
 * overflows. No-ops when the menu fits or the item is already fully visible, so
 * it never fights a user who has scrolled deliberately.
 *
 * `scrollTop` is adjusted directly rather than via `scrollIntoView`, which would
 * also scroll every scrollable ancestor — including the page behind the menu.
 */
function revealActiveItem(scroller: HTMLElement): void {
  if (scroller.scrollHeight <= scroller.clientHeight) return;

  const active = scroller.querySelector<HTMLElement>('[aria-current="page"]');
  if (!active) return;

  const scrollerBox = scroller.getBoundingClientRect();
  const activeBox = active.getBoundingClientRect();
  const fullyVisible = activeBox.top >= scrollerBox.top && activeBox.bottom <= scrollerBox.bottom;
  if (fullyVisible) return;

  scroller.scrollTop +=
    activeBox.top - scrollerBox.top - (scrollerBox.height - activeBox.height) / 2;
}

/**
 * Keeps the active item visible inside a scrolling menu, so the page you are on
 * is never hidden off-screen once the menu overflows.
 *
 * Driven by DOM observation — `aria-current` mutations and container resizes —
 * rather than by a dependency array, so callers get it without threading route
 * state or item counts in. That is what makes it safe to drop onto any menu.
 */
export function useMenuScroller(ref: React.RefObject<HTMLElement | null>): void {
  useEffect(() => {
    const scroller = ref.current;
    if (!scroller) return;

    // Coalesce bursts (React swaps `aria-current` off one item and onto another,
    // and resize observers fire repeatedly during a width transition) into a
    // single post-layout pass.
    let frame = 0;
    const schedule = () => {
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(() => revealActiveItem(scroller));
    };

    schedule();
    const settleTimer = setTimeout(schedule, SETTLE_MS);

    const observer = new MutationObserver(schedule);
    observer.observe(scroller, {
      subtree: true,
      attributes: true,
      attributeFilter: ['aria-current'],
    });

    // Catches viewport height changes, which is what makes a menu overflow in
    // the first place. Guarded for non-browser environments.
    const resizeObserver =
      typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(schedule);
    resizeObserver?.observe(scroller);

    return () => {
      cancelAnimationFrame(frame);
      clearTimeout(settleTimer);
      observer.disconnect();
      resizeObserver?.disconnect();
    };
  }, [ref]);
}
