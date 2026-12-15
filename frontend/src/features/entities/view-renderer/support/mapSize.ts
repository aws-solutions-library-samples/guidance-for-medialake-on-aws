/**
 * The `map` box's SIZE preset — the reader of
 * `section.style?.size`.
 *
 * `compact` is a rail minimap, `standard` a content card, `hero` a page-width map; a
 * closed enum because the component catalog's style block admits no raw dimension
 *. Only the map reads it — the server reports `style.size` on any other
 * component as inert configuration (ENTITYVIEW-012) — and
 * `backend/tests/entities/domain/test_contract_matches_its_readers.py` requires a
 * renderer source to spell the read `style?.size`, which {@link mapSizeOf} does.
 *
 * A LEAF module (no imports beyond types) so anything that sizes a map — the card, a
 * future skeleton spec — can read it without an import cycle through the section models.
 *
 * The heights are LITERAL Tailwind classes: this repo has no safelist, so an interpolated
 * `h-[${px}px]` would generate no CSS at all. The expanded class is the in-place ⛶ — the
 * escape hatch for a 200px rail minimap, which cannot hold two pins in one city apart at
 * a fit-all zoom (mockup B's own recorded cost).
 */

import type { ViewMapSize, ViewSectionDefinition } from '../types';

/** The presets, in the order the contract lists them. */
export const MAP_SIZE_PRESETS: readonly ViewMapSize[] = ['compact', 'standard', 'hero'];

/** What an absent preset means. Defaulted IN CODE: the contract applies no default. */
export const DEFAULT_MAP_SIZE: ViewMapSize = 'standard';

/** The section's size preset — `section.style?.size`, validated, defaulting to standard. */
export function mapSizeOf(section: ViewSectionDefinition): ViewMapSize {
  const size = section.style?.size;
  return size === 'compact' || size === 'standard' || size === 'hero' ? size : DEFAULT_MAP_SIZE;
}

/** The tile's height per preset, collapsed and expanded. Literal classes — see above. */
export const MAP_TILE_SIZE_CLASS: Readonly<
  Record<ViewMapSize, { collapsed: string; expanded: string }>
> = {
  compact: { collapsed: 'h-[200px]', expanded: 'h-[420px]' },
  standard: { collapsed: 'h-[320px]', expanded: 'h-[520px]' },
  hero: { collapsed: 'h-[520px]', expanded: 'h-[720px]' },
};

/**
 * The viewport a FIT is computed against, per preset, in CSS px.
 *
 * Nominal rather than measured, for the reason `StackedHeader`'s
 * `HEADER_MAP_VIEWPORT_PX` gives: it only picks the opening zoom, and being one step out
 * is invisible next to the alternative (a fit that ignores the box it fits into). The
 * width is the box's typical rendered width in its placement — the 300px rail, a content
 * column, the page — and the height is the tile height above.
 */
export const MAP_NOMINAL_VIEWPORT: Readonly<
  Record<
    ViewMapSize,
    { collapsed: { width: number; height: number }; expanded: { width: number; height: number } }
  >
> = {
  compact: { collapsed: { width: 300, height: 200 }, expanded: { width: 300, height: 420 } },
  standard: { collapsed: { width: 560, height: 320 }, expanded: { width: 560, height: 520 } },
  hero: { collapsed: { width: 1040, height: 520 }, expanded: { width: 1040, height: 720 } },
};
