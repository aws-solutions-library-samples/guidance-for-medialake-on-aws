/**
 * Virtual grid engine — TanStack Virtual over the app's inner scroller.
 */

export { VirtualCardGrid } from './VirtualCardGrid';
export type { VirtualCardGridProps } from './VirtualCardGrid';
export { VirtualCardList } from './VirtualCardList';
export type { VirtualCardListProps } from './VirtualCardList';
export { CardGridSkeleton } from './CardGridSkeleton';
export type { CardGridSkeletonProps } from './CardGridSkeleton';
export { useGridColumns } from './useGridColumns';
export {
  useRangeSelection,
  useAssetRangeSelectionController,
  useCardPressHandler,
  createRangeSelectionController,
  computeRange,
} from './useRangeSelection';
export type { CardSelectionController, RangeSelectionSnapshot } from './useRangeSelection';
export { useInfiniteScrollTrigger, shouldLoadMore } from './useInfiniteScrollTrigger';
export {
  computeColumnCount,
  computeColumnWidth,
  estimateRowHeight,
  dedupeById,
  chunkIntoRows,
} from './layoutMath';
export {
  MIN_COLUMN_WIDTHS,
  COMPACT_MIN_WIDTHS,
  GRID_GAP,
  MAX_COLUMNS,
  LIST_ROW_HEIGHTS,
  LOAD_MORE_THRESHOLD,
  STAGGER_MS,
} from './constants';
