/**
 * Anchor identity and every vertical offset the layout owes to fixed chrome — one
 * module, so the jump bar's height, the top chrome's height and the offset each
 * anchor reserves for them cannot drift apart.
 *
 * ## Why `scroll-margin-top: 6px` (DESIGN → Arrangement A) is wrong HERE
 *
 * That constant presumes the mock's scroll model, where the jump bar sits
 * *outside* the scrolling element. This app does not scroll the window: it scrolls
 * an inner container (`AppLayout`'s `<main class="… overflow-y-auto">`, exposed
 * through `AppScrollContext`), and the bar is `sticky` INSIDE that scroller. A 6px
 * margin would park every anchor underneath the bar — the target heading would be
 * scrolled to, and then covered.
 *
 * ## Why the bar's own height is not enough either
 *
 * `<main>` scrolls, but it does NOT start below the fixed `TopBar`. Its `pt-20`
 * positions *content* 80px down; a sticky box's containing rect is the
 * scrollport's **padding box**, whose top edge is `<main>`'s border edge at y=0 —
 * which is inside `TopBar`'s `top-[9px] h-[70px]` band (y = 9…79) painted at
 * `z-[15]` over `<main>`'s `z-10`. So `sticky top-0` pins the bar *behind the top
 * chrome*, and an anchor offset of only `bar + 6px` (41px) lands a jumped-to
 * heading at y=41 — also under it.
 *
 * Every offset in this module therefore adds {@link TOP_CHROME_HEIGHT_PX}. The
 * shipped anchor offset is `calc(80px + var(--ev-jump-bar-h) + 6px)`: the top
 * chrome, plus the bar's own height, plus the design system's 6px, which survives as the
 * additive gap so the intent is preserved rather than discarded.
 *
 * The offsets are applied as INLINE styles, not Tailwind classes. Three reasons: a
 * `scroll-mt-[…]` / `top-[…]` arbitrary value exists nowhere in this repo today
 * (no `scroll-margin-top` of any kind does), jsdom stores inline properties so the
 * *value* is assertable instead of only a class name being assertable, and a class
 * name cannot be derived from the constant that documents it. The one exception is
 * the rail's breakpoint-gated `max-height`, which needs a variant and therefore
 * reads {@link TOP_CHROME_HEIGHT_VAR} out of the CSS custom property this module
 * publishes.
 *
 * ## The page is a CONTAINER, and every layout breakpoint measures it
 *
 * See {@link PAGE_CONTAINER_CLASS}.
 */

import type { CSSProperties } from 'react';

/**
 * The jump bar's box height in px, decomposed so the rendered box and the declared
 * variable are the same *box*, not merely the same number.
 *
 * DESIGN gives chip padding (`8px 14px 9px`) and label size (11.5px/700) but no
 * bar height, so the height is derived from the chip. Two things the earlier
 * "8 + 17 + 9 + 1 hairline" derivation did not survive:
 *
 * - `text-[11.5px]` sets font-size only, so the line box was whatever leading was
 *   inherited. `JumpBar` now pins {@link JUMP_BAR_BOX.labelLineHeight} explicitly
 *   as `leading-[17px]`.
 * - the active chip's 2px bottom border is inside its border-box, so it has to
 *   come out of the padding rather than be added on top of it. the design system's 9px
 *   bottom pad is therefore spent as 7px padding + the 2px border.
 *
 * Sum: 8 + 17 + 7 + 2 = 34px of chip, inside the nav's 34px content box, under the
 * 1px hairline that closes the row = 35px of nav. Pinned in
 * `__tests__/arrangements.test.tsx`.
 */
export const JUMP_BAR_BOX = {
  /** Chip `pt-2`. */
  chipPaddingTop: 8,
  /** Chip label `leading-[17px]` — pinned, not inherited. */
  labelLineHeight: 17,
  /** Chip `pb-[7px]` — the design system's 9px, less the 2px the active border consumes. */
  chipPaddingBottom: 7,
  /** Chip `border-b-2`, present on every chip so the active state adds no height. */
  chipActiveBorder: 2,
  /** The nav's `border-b` hairline that closes the row. */
  hairline: 1,
} as const;

/** The jump bar's box height in px. See {@link JUMP_BAR_BOX} for the derivation. */
export const JUMP_BAR_HEIGHT_PX =
  JUMP_BAR_BOX.chipPaddingTop +
  JUMP_BAR_BOX.labelLineHeight +
  JUMP_BAR_BOX.chipPaddingBottom +
  JUMP_BAR_BOX.chipActiveBorder +
  JUMP_BAR_BOX.hairline;

/**
 * The height of the app's fixed top chrome, in px.
 *
 * **Derivation, so a layout change has exactly one place to land:** `AppLayout`
 * gives the scrolling `<main>` a `pt-20` (Tailwind `20` = 5rem = 80px) whose only
 * job is to position content clear of `TopBar`, which is `fixed top-[9px]` with
 * `h-[70px]` — the band y = 9…79. 80px is the padding that clears it, so it is
 * also the distance a sticky box inside `<main>` must be pushed down to sit below
 * the same chrome. If `AppLayout`'s `pt-20` or `TopBar`'s band changes, change
 * this constant and every offset in this module follows.
 */
export const TOP_CHROME_HEIGHT_PX = 80;

/** the design system's `scroll-margin-top: 6px`, kept as the additive gap above an anchor. */
export const ANCHOR_SCROLL_GAP_PX = 6;

/** The custom property the bar height is published as. */
export const JUMP_BAR_HEIGHT_VAR = '--ev-jump-bar-h';

/**
 * The custom property the top-chrome height is published as. Exists because the
 * rail's bounded `max-height` is breakpoint-gated and so has to be a Tailwind
 * arbitrary value, which can read a custom property but not a TS constant.
 */
export const TOP_CHROME_HEIGHT_VAR = '--ev-top-chrome-h';

/**
 * The identity rail's height ceiling, published as a property so a host can replace it.
 *
 * ## Why the ceiling is not simply `100vh - chrome`
 *
 * The cap exists because a `sticky` box taller than its scrollport pins at its `top` and
 * never unsticks, so anything below the fold inside it is permanently unreachable. The
 * cap therefore has to be **the scrollport's height**, and `100vh - chrome` is only a
 * good name for that on the reader's page, where the scrollport is `<main>` — a box that
 * really is the viewport less the fixed chrome.
 *
 * In the view builder's preview it is not. That surface scrolls a container nested inside
 * a workspace, so its scrollport is several hundred pixels shorter than the window, and
 * `100vh - 0` gave the rail a ceiling *taller than the box it lives in* — the identical
 * defect one level down from the chrome offset, and one that was measured on a deployed
 * build rather than reasoned about.
 *
 * There is no CSS length for "the nearest scrollport's height". `cqh` would need
 * `container-type: size` on the scroller and depends on an inline-size container being
 * skipped for the block axis — true per spec, silent if wrong. So the host measures its
 * own scrollport and publishes the number, and the DEFAULT is the reader's expression, so
 * a page that says nothing behaves exactly as it did.
 *
 * No reader today: the identity rail now runs its full length and scrolls with the page
 * (see `IdentityRail`), so nothing consumes this ceiling. It is still published so a rail
 * that pins again has the measured value to read.
 */
export const RAIL_MAX_HEIGHT_VAR = '--ev-rail-max-h';

/** The reader's rail ceiling: the viewport, less whatever chrome sits above the page. */
export const READER_RAIL_MAX_HEIGHT = `calc(100vh - var(${TOP_CHROME_HEIGHT_VAR}))`;

/**
 * The page root is a size CONTAINER, and every layout breakpoint in this renderer is
 * a container query against it rather than a viewport query.
 *
 * ## Why, and what it changes
 *
 * The renderer never fills the window. On a reader's page it sits inside `AppLayout`'s
 * `<main>`, inboard of the app sidebar; in the view builder's preview it sits inside a
 * frame whose width IS the device toggle. A viewport query in either place answers a
 * question nobody asked — "how wide is the browser" — when the layout decision depends
 * entirely on "how wide is this page".
 *
 * Two consequences, both wanted:
 *
 * - **A reader's page stacks when its own column is narrow**, not when the window is.
 *   At a window width just over 1024px the content region is meaningfully narrower than
 *   that, and the side-by-side rail it used to claim did not fit.
 * - **The builder's device toggle tells the truth.** It sets a `max-width` on the
 *   preview frame; with viewport queries a 390px frame on a 1440px monitor still laid
 *   the 300px rail out beside the content, so the one control whose entire job is
 *   "show me the narrow layout" showed the wide one. That is the defect this exists to
 *   remove — a preview that lies is worse than no preview.
 *
 * The thresholds are UNCHANGED (640px and 1024px, spelled `@min-[640px]:` and
 * `@min-[1024px]:`). Tailwind's named container scale is a different set of numbers
 * from its viewport scale — `@lg` is 512px, not 1024px — so the pixel values are
 * written out rather than renamed, which keeps the conversion provably behaviour-
 * preserving at any given page width.
 *
 * `100vh` stays viewport-relative wherever it appears: a scroll ceiling is about the
 * reader's screen, not the page's column.
 *
 * ## It is not free: `container-type: inline-size` brings CONTAINMENT
 *
 * The property is not a query registration and nothing else — per spec it also applies
 * `contain: layout inline-size` to the element. Three consequences worth knowing before
 * anything new is added inside this subtree:
 *
 * - **The page root becomes a containing block for `position: fixed`** as well as
 *   `absolute` descendants, so a `fixed` box added inside it would position against the
 *   page rather than the viewport. Nothing in the renderer is `fixed` today; every
 *   page-level surface (version history, the asset picker, the graph modal) is PORTALED
 *   out of this subtree by RAC, which is also why none of them can read a container
 *   query from here.
 * - **It is a new stacking context and a new block formatting context.** Sticky
 *   descendants still work — `sticky` is scroll-relative, not containment-relative — and
 *   the rail and the jump bar both rely on that.
 * - **Inline-size containment means the element's width ignores its contents.** A
 *   `max-content`-sized child can no longer widen the page; it overflows instead. The
 *   layout is width-driven everywhere here (`flex-1`, `w-[300px]`, grid fractions), so
 *   nothing depended on the other direction — but a future intrinsically-sized element
 *   would need `overflow-x` handling of its own, the way the jump bar already has.
 */
export const PAGE_CONTAINER_CLASS = '@container';

/**
 * The anchor offset. Not `6px`, and not `bar + 6px` either — the whole point is
 * that the fixed top chrome AND the sticky bar are both inside this value.
 */
export const ANCHOR_SCROLL_MARGIN_TOP = `calc(var(${TOP_CHROME_HEIGHT_VAR}) + var(${JUMP_BAR_HEIGHT_VAR}) + ${ANCHOR_SCROLL_GAP_PX}px)`;

/**
 * Declare `--ev-jump-bar-h` and `--ev-top-chrome-h` for a subtree. Applied to the
 * renderer root, not to the bar: rail section headings are anchors too and are not
 * inside the bar's subtree.
 *
 * ## `topChromePx` exists because the page has TWO homes
 *
 * On a reader's page the renderer sits under fixed app chrome 80px tall, and every vertical
 * offset in this module accounts for it: the sticky rail's `top`, the rail's
 * `100vh - chrome` ceiling, and the anchor scroll margin.
 *
 * In the view builder's PREVIEW none of that is true. The preview scrolls its own container,
 * inside a frame, under no app chrome — so the reader's 80px is simply wrong there. It made
 * the rail pin 80px too low, gave the rail a ceiling taller than its own scrollport, and
 * parked every jumped-to anchor 80px past its heading.
 *
 * So the offset is an ARGUMENT with the reader's value as its default, and the surface says
 * which one it is. It is published as a custom property rather than passed down as a prop
 * because two of its three readers are Tailwind arbitrary values, which can interpolate a
 * variable and cannot interpolate a constant.
 */
export function layoutVarsStyle(
  topChromePx: number = TOP_CHROME_HEIGHT_PX,
  railMaxHeight: string = READER_RAIL_MAX_HEIGHT
): CSSProperties {
  return {
    [JUMP_BAR_HEIGHT_VAR]: `${JUMP_BAR_HEIGHT_PX}px`,
    [TOP_CHROME_HEIGHT_VAR]: `${topChromePx}px`,
    [RAIL_MAX_HEIGHT_VAR]: railMaxHeight,
  } as CSSProperties;
}

/**
 * The `top` a `sticky` box inside `<main>` needs so it pins *below* the fixed top
 * chrome rather than behind it. Used by the jump bar.
 */
export function stickyTopStyle(): CSSProperties {
  // The VARIABLE, not the constant. Both are 80px on a reader's page, and the difference
  // matters in the view builder's preview, which scrolls its own container and sits under
  // no app chrome at all — see `layoutVarsStyle`. A literal here pinned the preview's rail
  // 80px below where it belonged, and made the rail's `100vh - 80px` ceiling exceed its
  // real scrollport.
  return { top: `var(${TOP_CHROME_HEIGHT_VAR})` };
}

/** The style every anchor (group band label, section heading) carries. */
export function anchorScrollStyle(): CSSProperties {
  return { scrollMarginTop: ANCHOR_SCROLL_MARGIN_TOP };
}

/**
 * The DOM id a group's chip anchors to.
 *
 * Group ids are author-supplied strings (`minLength: 1`, otherwise unconstrained),
 * and a space or a `#` in an id attribute is invalid HTML, so unsafe characters
 * are mapped to `_`. Two ids differing only in unsafe characters would collide;
 * that is accepted as a far smaller risk than emitting an invalid id, and the
 * builder authors slugs.
 */
export function groupAnchorId(groupId: string): string {
  return `ev-group-${groupId.replace(/[^A-Za-z0-9_-]/g, '_')}`;
}

/** The DOM id a section heading answers to, for a single-section group's chip. */
export function sectionAnchorId(sectionId: string): string {
  return `ev-section-${sectionId.replace(/[^A-Za-z0-9_-]/g, '_')}`;
}
