/**
 * VirtualCardGrid — the TanStack Virtual row-based card grid engine.
 *
 * Architecture:
 * - ROWS are virtualized; each row is a CSS grid of columnCount cards
 * - scroll element = AppScrollContext (AppLayout's <main>), falling back
 *   to getScrollParent for detached rendering (Storybook)
 * - scrollMargin = the grid's offset inside the scroller (toolbar/header
 *   precede it); rows translateY(start - scrollMargin)
 * - estimateSize is deterministic (aspect-locked media + chrome), rows
 *   carry data-index + measureElement for correction; media boxes never
 *   change height on image load, so there are NO measurement loops.
 *   That default estimate describes the ASSET card. A surface whose cards are
 *   a different shape passes `uniformRowHeight` instead, which is exact and
 *   turns measurement off — see the prop's doc for why measuring an
 *   inaccurately-estimated ragged grid does not converge.
 * - infinite scroll derives from the last virtual row (no
 *   IntersectionObserver); items are deduped by id before chunking
 * - entry stagger: unseen items' CELL WRAPPERS get animate-card-enter with
 *   reading-order delays (batch-local step * STAGGER_MS, capped) so pages
 *   fill row by row; re-scrolled rows render instantly.
 *   The animation lives on the wrapper, the hover lift on CardRoot —
 *   different elements, no transform fight. motion-safe gated.
 */

import { useEffect, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import { useVirtualizer } from '@tanstack/react-virtual';
import type { PressEvent } from 'react-aria';
import { Spinner } from '@/shared/components/ui/primitives';
import { useAppScrollElement, getScrollParent } from '@/shared/components/layout/AppScrollContext';
import { useCardConfig } from '../context/CardConfigContext';
import type { CardConfig } from '../types';
import { useGridColumns } from './useGridColumns';
import { useCardPressHandler, type CardSelectionController } from './useRangeSelection';
import { useInfiniteScrollTrigger } from './useInfiniteScrollTrigger';
import { chunkIntoRows, dedupeById, estimateRowHeight } from './layoutMath';
import {
  MIN_COLUMN_WIDTHS,
  COMPACT_MIN_WIDTHS,
  GRID_GAP,
  MAX_COLUMNS,
  OVERSCAN,
  STAGGER_MS,
  STAGGER_MAX_STEPS,
} from './constants';

export interface VirtualCardGridProps<T extends { id: string }> {
  /** Items in display order (deduped internally by id). */
  items: T[];
  /**
   * Card factory. The grid supplies the modifier-aware press handler
   * (open / cmd-toggle / shift-range) — wire it to the card's onPress.
   */
  renderCard: (item: T, onPress: (e: PressEvent) => void) => ReactNode;
  /** Compact families use the compact min-width scale. */
  variant?: 'full' | 'compact';
  minColumnWidth?: number;
  maxColumns?: number;
  gap?: number;
  hasNextPage?: boolean;
  isFetchingNextPage?: boolean;
  onLoadMore?: () => void;
  /** Plain press opens the item. Modifier presses also open unless selectionController opts in. */
  onOpen?: (item: T) => void;
  /** Explicit selection behavior. Omit for an open-only grid. */
  selectionController?: CardSelectionController<T>;
  /**
   * EXACT height of one row's content, for a surface whose cards are all the same height.
   *
   * Supplying this asserts uniformity, and the grid acts on that assertion: it sizes rows
   * from this instead of the asset-shaped estimate in `layoutMath.estimateRowHeight`, and
   * it stops measuring rows in the DOM.
   *
   * Both halves matter. The default estimate describes the asset card — a single-line title
   * plus one row per `config.visibleFields` entry — so a surface whose card is a different
   * shape gets a wrong estimate, and `measureElement` then corrects each row by a different
   * amount. Every correction rewrites `getTotalSize()`, which re-translates every row below
   * it, which the `scrollMargin` ResizeObserver observes (it watches this grid's own
   * height), which can re-translate them again. With a uniform, exactly-known height there
   * is nothing to correct, so the cycle cannot start — that is the point of the prop, not a
   * micro-optimisation.
   *
   * A surface that cannot promise uniformity must NOT pass this: an inexact "exact" height
   * with measurement disabled leaves rows permanently overlapping or gapped. Leaving it
   * undefined keeps the estimate-plus-measure behaviour, which is correct for ragged rows.
   */
  uniformRowHeight?: (args: { columnWidth: number; config: CardConfig }) => number;
  'aria-label': string;
  className?: string;
}

export function VirtualCardGrid<T extends { id: string }>({
  items,
  renderCard,
  variant = 'full',
  minColumnWidth,
  maxColumns = MAX_COLUMNS,
  gap = GRID_GAP,
  hasNextPage = false,
  isFetchingNextPage = false,
  onLoadMore,
  onOpen,
  selectionController,
  uniformRowHeight,
  'aria-label': ariaLabel,
  className,
}: VirtualCardGridProps<T>) {
  const config = useCardConfig();
  const containerRef = useRef<HTMLDivElement | null>(null);

  // Scroll element + scrollMargin
  const appScrollElement = useAppScrollElement();
  const [fallbackScrollElement, setFallbackScrollElement] = useState<HTMLElement | null>(null);
  const scrollElement = appScrollElement ?? fallbackScrollElement;

  useEffect(() => {
    if (appScrollElement || !containerRef.current) return;
    setFallbackScrollElement(
      getScrollParent(containerRef.current) ??
        (document.scrollingElement as HTMLElement | null) ??
        document.documentElement
    );
  }, [appScrollElement]);

  // The grid's offset inside the scroller (header/toolbar precede it).
  // Layout effect: measured before paint so rows never flash at the wrong
  // offset. Recomputed on layout resize — headers wrap responsively.
  const [scrollMargin, setScrollMargin] = useState(0);
  useLayoutEffect(() => {
    const grid = containerRef.current;
    if (!grid || !scrollElement) return;

    const compute = () => {
      const margin =
        grid.getBoundingClientRect().top -
        scrollElement.getBoundingClientRect().top +
        scrollElement.scrollTop;
      setScrollMargin((prev) => (Math.abs(prev - margin) < 1 ? prev : margin));
    };
    compute();

    const observer = new ResizeObserver(compute);
    observer.observe(scrollElement);
    observer.observe(grid);
    return () => observer.disconnect();
  }, [scrollElement]);

  // Columns + rows
  const resolvedMinWidth =
    minColumnWidth ??
    (variant === 'compact' ? COMPACT_MIN_WIDTHS[config.size] : MIN_COLUMN_WIDTHS[config.size]);

  const { columnCount, columnWidth } = useGridColumns(containerRef, {
    minColumnWidth: resolvedMinWidth,
    gap,
    maxColumns,
  });

  const deduped = useMemo(() => dedupeById(items), [items]);
  const rows = useMemo(() => chunkIntoRows(deduped, columnCount), [deduped, columnCount]);
  const orderedIds = useMemo(() => deduped.map((item) => item.id), [deduped]);

  // Virtualizer
  //
  // `uniformRowHeight` wins when the surface supplies it — see the prop's doc. The
  // fallback is the asset-shaped estimate, which stays the default because a ragged
  // grid genuinely needs estimate-plus-measure.
  const estimatedRowHeight = useMemo(
    () =>
      uniformRowHeight
        ? uniformRowHeight({ columnWidth, config }) + gap
        : estimateRowHeight({
            columnWidth,
            aspectRatio: config.aspectRatio,
            showMetadata: config.showMetadata,
            visibleFieldCount: config.visibleFields.length,
            hasActionBar: config.interactionMode === 'full',
          }),
    [uniformRowHeight, columnWidth, config, gap]
  );

  const rowCount = rows.length;
  const virtualizer = useVirtualizer({
    count: rowCount + (hasNextPage ? 1 : 0), // +1 loader row
    getScrollElement: () => scrollElement,
    estimateSize: () => estimatedRowHeight,
    overscan: OVERSCAN,
    scrollMargin,
  });

  // Re-measure on DISCRETE config changes only (size/aspect/fields/columns)
  // — never per-render, and never on media load (aspect-locked boxes).
  useEffect(() => {
    virtualizer.measure();
    if (uniformRowHeight) return;
    // `measure()` forgets every measured row, and this effect runs AFTER the rows it
    // forgets were measured: a row is measured when it mounts and when its ResizeObserver
    // reports a change, both before a passive effect. A mounted row whose size is now
    // settled is never reported again, so it would keep the estimate. The estimate is
    // asset-shaped, and on a shorter card (a collection) that is a gap of a card's height
    // between rows. So measure the mounted rows again, here, after the reset.
    //
    // `getVirtualItems()` first: it rebuilds the virtualizer's row sizes from the now
    // empty cache. Until it has, those sizes are still the forgotten measurements, a
    // re-measured row compares equal to them, and nothing is stored.
    virtualizer.getVirtualItems();
    containerRef.current
      ?.querySelectorAll<HTMLElement>(':scope > div > [data-index]')
      .forEach((row) => virtualizer.measureElement(row));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [estimatedRowHeight, columnCount]);

  const virtualRows = virtualizer.getVirtualItems();

  // Infinite scroll
  useInfiniteScrollTrigger({
    lastVisibleRowIndex: virtualRows[virtualRows.length - 1]?.index,
    rowCount,
    hasNextPage,
    isFetchingNextPage,
    onLoadMore,
  });

  // Selection is opt-in. Without a controller every press, including a
  // modifier press, follows the ordinary open path.
  const handleItemPress = useCardPressHandler(orderedIds, onOpen, selectionController);

  // Entry animation runs ONCE per item id for the grid's lifetime. Tracking
  // ids (not row indexes) and never clearing means refetches, favorites
  // merges, sort flips and new-page appends can't replay animations on
  // already-visible cards — only genuinely new items animate in.
  const seenItemIdsRef = useRef(new Set<string>());

  // Stagger delays are assigned in READING ORDER across the batch of cards
  // mounting THIS render (rows map top→bottom, cells left→right), so a new
  // page fills row by row — never in column stripes (which read as cards
  // "adding in" at the top right). Render-local counter by design.
  let staggerStep = 0;

  return (
    <div ref={containerRef} aria-label={ariaLabel} role="list" className={className}>
      <div className="relative w-full" style={{ height: virtualizer.getTotalSize() }}>
        {virtualRows.map((vRow) => {
          const isLoaderRow = vRow.index >= rowCount;
          const rowItems = isLoaderRow ? [] : rows[vRow.index];

          return (
            <div
              key={vRow.key}
              data-index={vRow.index}
              // Dynamic measurement ONLY for a ragged grid. With `uniformRowHeight` the
              // size is already exact, and measuring would re-introduce the
              // measure → resize → re-translate cycle the prop exists to prevent.
              ref={uniformRowHeight ? undefined : virtualizer.measureElement}
              className="absolute left-0 w-full"
              style={{
                transform: `translateY(${vRow.start - scrollMargin}px)`,
                display: 'grid',
                gridTemplateColumns: `repeat(${columnCount}, minmax(0, 1fr))`,
                gap,
                paddingBottom: gap,
              }}
            >
              {isLoaderRow ? (
                <div
                  className="col-span-full flex items-center justify-center py-6"
                  data-testid="grid-loader-row"
                >
                  <Spinner />
                </div>
              ) : (
                rowItems.map((item) => {
                  const isNewItem = !seenItemIdsRef.current.has(item.id);
                  if (isNewItem) seenItemIdsRef.current.add(item.id);
                  const delayStep = isNewItem ? Math.min(staggerStep++, STAGGER_MAX_STEPS) : 0;
                  return (
                    <div
                      key={item.id}
                      role="listitem"
                      className={isNewItem ? 'motion-safe:animate-card-enter' : undefined}
                      style={
                        isNewItem ? { animationDelay: `${delayStep * STAGGER_MS}ms` } : undefined
                      }
                    >
                      {renderCard(item, (e) => handleItemPress(item, e))}
                    </div>
                  );
                })
              )}
            </div>
          );
        })}
      </div>
    </div>
  );
}
