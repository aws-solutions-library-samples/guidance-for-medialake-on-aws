/**
 * The library pane's items, and the one place a library item becomes a component key.
 *
 * ## One row per registered component
 *
 * Every component in `COMPONENT_REGISTRY` is a draggable row, so an author picks the widget
 * they want rather than dropping a neighbour and changing its renderer afterwards. The
 * product direction is one configurable page shell where admins PICK widgets; the earlier
 * nine-row list hid `field-group`, `asset-table`, `relationship-table` and `hierarchy-cards`
 * behind a renderer switch in the inspector, so two widgets that look nothing alike
 * (`relationship-list` and `relationship-table`) were one row.
 * `__tests__/libraryItems.test.ts` gates BOTH directions: every row resolves to a registered
 * component, and every registered component has a row, so a new widget cannot ship
 * unpickable and a row cannot add a section the renderer would degrade.
 *
 * Not in the library, on purpose: the **header**. It is not a section: it is a single object
 * on the definition body, never placed, never counted against the budget, so a dropped one
 * would have nowhere to go. The canvas renders it with select-to-configure chrome.
 *
 * ## Groups, and the order inside them
 *
 * Rows sit under short headings ({@link LIBRARY_GROUPS}) so the list stays scannable. Order
 * is authored, not derived: groups run from what every page has to the catch-all, and inside
 * a group the most-used widget comes first (which is not the contract's enum order and should
 * not be pinned to it).
 *
 * ## What a drop creates
 *
 * `addSection(body, item.component)` — a section with no bindings, which every component
 * renders as its designed "not bound yet" state, so a dropped row is never an invalid or
 * blank section.
 *
 * ## Why the icon is a string
 *
 * The glyphs are content, not iconography from an icon set, and every one is decorative next
 * to a text label — so they are inert strings rendered `aria-hidden`, not components.
 */

import type { ViewComponentKey } from '@/features/entities/view-renderer';

/** The headings the library rows are grouped under, in display order. */
export type LibraryGroupId = 'details' | 'media' | 'relationships' | 'time-place' | 'other';

/** One draggable library row. */
export interface LibraryItem {
  /** Stable dnd id AND test id suffix. */
  id: string;
  /** The component a drop creates. */
  component: ViewComponentKey;
  /** Decorative glyph, rendered `aria-hidden`. */
  glyph: string;
  /** The heading the row sits under. */
  group: LibraryGroupId;
}

/**
 * The library, grouped, most-used first inside each group.
 *
 * The array is already in display order (groups in {@link LIBRARY_GROUPS} order, rows in
 * authored order within a group), which `__tests__/libraryItems.test.ts` pins.
 */
export const LIBRARY_ITEMS: readonly LibraryItem[] = [
  { id: 'metadata', component: 'metadata-table', glyph: '☰', group: 'details' },
  { id: 'field-group', component: 'field-group', glyph: '☷', group: 'details' },
  { id: 'facts-strip', component: 'facts-strip', glyph: '▭', group: 'details' },
  { id: 'assets', component: 'asset-gallery', glyph: '▦', group: 'media' },
  { id: 'asset-table', component: 'asset-table', glyph: '▤', group: 'media' },
  { id: 'relationships', component: 'relationship-list', glyph: '◈', group: 'relationships' },
  {
    id: 'relationship-table',
    component: 'relationship-table',
    glyph: '▥',
    group: 'relationships',
  },
  { id: 'hierarchy-cards', component: 'hierarchy-cards', glyph: '⇡', group: 'relationships' },
  { id: 'sequence', component: 'sequence-strip', glyph: '⇄', group: 'relationships' },
  { id: 'entity-graph', component: 'entity-graph', glyph: '❖', group: 'relationships' },
  { id: 'timeline', component: 'timeline', glyph: '⧖', group: 'time-place' },
  { id: 'segment-bar', component: 'segment-bar', glyph: '▬', group: 'time-place' },
  { id: 'map', component: 'map', glyph: '⌖', group: 'time-place' },
  { id: 'graph', component: 'graph-launcher', glyph: '⊞', group: 'other' },
  { id: 'help', component: 'help-block', glyph: 'ⓘ', group: 'other' },
] as const;

/** The group headings, in display order. */
export const LIBRARY_GROUPS: readonly LibraryGroupId[] = [
  'details',
  'media',
  'relationships',
  'time-place',
  'other',
];

/** The rows of one group, in authored order. */
export function libraryItemsIn(group: LibraryGroupId): LibraryItem[] {
  return LIBRARY_ITEMS.filter((item) => item.group === group);
}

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
