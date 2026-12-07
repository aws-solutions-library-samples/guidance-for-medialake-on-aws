/**
 * The library pane's items, and the one place a library item becomes a component key.
 *
 * ## Nine items, twelve component keys
 *
 * The mock's library lists nine draggables; the contract's registry has twelve keys.
 * The difference is not a mistake in either — it is the difference between what an
 * author picks and what the renderer resolves:
 *
 * - **Metadata** is `metadata-table`; `field-group` is the same family and reached by
 *   changing the renderer in the inspector rather than by a second library row.
 * - **Assets** is `asset-gallery`; `asset-table` is the same family.
 * - **Relationships** is `relationship-list`; `relationship-table` and `hierarchy-cards`
 *   are the same family.
 * - **Header** is in the mock's library and is NOT a section at all. It is excluded
 *   here: dropping a header onto the canvas would have to create something the
 *   contract has no place for (the header is a single object on the body, never
 *   placed, never counted), so the library cannot offer it. The canvas still renders
 *   the header with select-to-configure chrome — it is simply not a library item.
 *
 * So this table is deliberately NOT a 1:1 mirror of `COMPONENT_REGISTRY`, and
 * `__tests__/libraryItems.test.ts` gates the direction that matters: every id here
 * resolves to a REGISTERED component key, so a library row can never add a section the
 * renderer would degrade.
 *
 * ## Why the icon is a string
 *
 * The mock draws glyphs (`☰`, `▦`, `◈`). They are content, not iconography from an
 * icon set, and every one is decorative next to a text label — so they are inert
 * strings rendered `aria-hidden`, not components.
 */

import type { ViewComponentKey } from '@/features/entities/view-renderer';

/** One draggable library row. */
export interface LibraryItem {
  /** Stable dnd id AND i18n key suffix. */
  id: string;
  /** The component a drop creates. */
  component: ViewComponentKey;
  /** Decorative glyph, rendered `aria-hidden`. */
  glyph: string;
}

/**
 * The library, in the mock's order.
 *
 * Order is authored rather than derived: it runs from the most common section an
 * author reaches for to the least, which is not the contract's enum order and should
 * not be pinned to it.
 */
export const LIBRARY_ITEMS: readonly LibraryItem[] = [
  { id: 'metadata', component: 'metadata-table', glyph: '☰' },
  { id: 'assets', component: 'asset-gallery', glyph: '▦' },
  { id: 'relationships', component: 'relationship-list', glyph: '◈' },
  { id: 'timeline', component: 'timeline', glyph: '⧖' },
  { id: 'sequence', component: 'sequence-strip', glyph: '⇄' },
  { id: 'map', component: 'map', glyph: '⌖' },
  { id: 'graph', component: 'graph-launcher', glyph: '⊞' },
  { id: 'entity-graph', component: 'entity-graph', glyph: '❖' },
  { id: 'help', component: 'help-block', glyph: 'ⓘ' },
] as const;

/** The dnd draggable id prefix, so a drop can tell a library item from a section. */
export const LIBRARY_DRAG_PREFIX = 'library:';

/** The dnd id for a library item. */
export function libraryDragId(item: LibraryItem): string {
  return `${LIBRARY_DRAG_PREFIX}${item.id}`;
}

/** Whether a dnd id came from the library rather than from the canvas. */
export function isLibraryDragId(id: string): boolean {
  return id.startsWith(LIBRARY_DRAG_PREFIX);
}

/** The library item a dnd id names, or `null` when it names none. */
export function libraryItemFromDragId(id: string): LibraryItem | null {
  if (!isLibraryDragId(id)) return null;
  const itemId = id.slice(LIBRARY_DRAG_PREFIX.length);
  return LIBRARY_ITEMS.find((item) => item.id === itemId) ?? null;
}
