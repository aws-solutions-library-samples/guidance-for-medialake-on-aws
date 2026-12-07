/**
 * VirtualCardList — the list view: same engine, one column, horizontal
 * cards with FIXED height estimates (horizontal cards have deterministic
 * heights, so no measurement is needed at all).
 */

import { useEffect, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import { useVirtualizer } from '@tanstack/react-virtual';
import type { PressEvent } from 'react-aria';
import { Spinner } from '@/shared/components/ui/primitives';
import { useAppScrollElement, getScrollParent } from '@/shared/components/layout/AppScrollContext';
import { useCardConfig } from '../context/CardConfigContext';
import { useCardPressHandler, type CardSelectionController } from './useRangeSelection';
import { useInfiniteScrollTrigger } from './useInfiniteScrollTrigger';
import { dedupeById } from './layoutMath';
import { GRID_GAP, LIST_ROW_HEIGHTS, OVERSCAN } from './constants';

export interface VirtualCardListProps<T extends { id: string }> {
  items: T[];
  renderCard: (item: T, onPress: (e: PressEvent) => void) => ReactNode;
  hasNextPage?: boolean;
  isFetchingNextPage?: boolean;
  onLoadMore?: () => void;
  onOpen?: (item: T) => void;
  /** Explicit selection behavior. Omit for an open-only list. */
  selectionController?: CardSelectionController<T>;
  'aria-label': string;
  className?: string;
}

export function VirtualCardList<T extends { id: string }>({
  items,
  renderCard,
  hasNextPage = false,
  isFetchingNextPage = false,
  onLoadMore,
  onOpen,
  selectionController,
  'aria-label': ariaLabel,
  className,
}: VirtualCardListProps<T>) {
  const config = useCardConfig();
  const containerRef = useRef<HTMLDivElement | null>(null);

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

  const [scrollMargin, setScrollMargin] = useState(0);
  useLayoutEffect(() => {
    const list = containerRef.current;
    if (!list || !scrollElement) return;
    const compute = () => {
      const margin =
        list.getBoundingClientRect().top -
        scrollElement.getBoundingClientRect().top +
        scrollElement.scrollTop;
      setScrollMargin((prev) => (Math.abs(prev - margin) < 1 ? prev : margin));
    };
    compute();
    const observer = new ResizeObserver(compute);
    observer.observe(scrollElement);
    observer.observe(list);
    return () => observer.disconnect();
  }, [scrollElement]);

  const deduped = useMemo(() => dedupeById(items), [items]);
  const orderedIds = useMemo(() => deduped.map((item) => item.id), [deduped]);
  const rowHeight = LIST_ROW_HEIGHTS[config.size] + GRID_GAP;

  const virtualizer = useVirtualizer({
    count: deduped.length + (hasNextPage ? 1 : 0),
    getScrollElement: () => scrollElement,
    estimateSize: () => rowHeight,
    overscan: OVERSCAN,
    scrollMargin,
  });

  useEffect(() => {
    virtualizer.measure();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [rowHeight]);

  const virtualRows = virtualizer.getVirtualItems();

  useInfiniteScrollTrigger({
    lastVisibleRowIndex: virtualRows[virtualRows.length - 1]?.index,
    rowCount: deduped.length,
    hasNextPage,
    isFetchingNextPage,
    onLoadMore,
  });

  const handleItemPress = useCardPressHandler(orderedIds, onOpen, selectionController);

  return (
    <div ref={containerRef} aria-label={ariaLabel} role="list" className={className}>
      <div className="relative w-full" style={{ height: virtualizer.getTotalSize() }}>
        {virtualRows.map((vRow) => {
          const isLoaderRow = vRow.index >= deduped.length;
          const item = isLoaderRow ? undefined : deduped[vRow.index];

          return (
            <div
              key={vRow.key}
              data-index={vRow.index}
              className="absolute left-0 w-full"
              style={{
                transform: `translateY(${vRow.start - scrollMargin}px)`,
                height: vRow.size - GRID_GAP,
              }}
              role={isLoaderRow ? undefined : 'listitem'}
            >
              {isLoaderRow || !item ? (
                <div
                  className="flex items-center justify-center py-6"
                  data-testid="list-loader-row"
                >
                  <Spinner />
                </div>
              ) : (
                <div className="h-full">{renderCard(item, (e) => handleItemPress(item, e))}</div>
              )}
            </div>
          );
        })}
      </div>
    </div>
  );
}
