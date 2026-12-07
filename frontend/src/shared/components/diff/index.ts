/**
 * Shared diff components.
 *
 * `DiffViewer` (Monaco) is deliberately NOT re-exported here. Its module runs
 * `setupMonaco()` at import, so a barrel that included it would drag the editor
 * — and its `document.queryCommandSupported` call — into every consumer of the
 * lightweight grid, including tests under jsdom. Import it from
 * `@/shared/components/diff/DiffViewer` and lazy-load it, as the grid does.
 */

export { StructuredDiffGrid, type StructuredDiffGridProps } from './StructuredDiffGrid';
export { DIFF_THEME_NAME } from './diffTheme';
export type { DiffViewerProps } from './DiffViewer';
