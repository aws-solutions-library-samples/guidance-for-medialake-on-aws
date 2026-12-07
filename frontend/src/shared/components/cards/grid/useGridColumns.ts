/**
 * useGridColumns — responsive column math from a ResizeObserver.
 *
 * rAF-throttled: resize storms (panel drags, window resizes) coalesce to
 * one recompute per frame. Returns { columnCount, columnWidth,
 * containerWidth } for the observed element.
 */

import { useLayoutEffect, useState, type RefObject } from 'react';
import { computeColumnCount, computeColumnWidth } from './layoutMath';
import { GRID_GAP, MAX_COLUMNS } from './constants';

export interface UseGridColumnsOptions {
  minColumnWidth: number;
  gap?: number;
  maxColumns?: number;
}

export interface GridColumns {
  columnCount: number;
  columnWidth: number;
  containerWidth: number;
}

export function useGridColumns(
  containerRef: RefObject<HTMLElement | null>,
  { minColumnWidth, gap = GRID_GAP, maxColumns = MAX_COLUMNS }: UseGridColumnsOptions
): GridColumns {
  const [state, setState] = useState<GridColumns>(() => ({
    columnCount: 1,
    columnWidth: minColumnWidth,
    containerWidth: 0,
  }));

  useLayoutEffect(() => {
    const el = containerRef.current;
    if (!el) return;

    let frame = 0;

    const update = (width: number) => {
      const columnCount = computeColumnCount(width, minColumnWidth, gap, maxColumns);
      const columnWidth = computeColumnWidth(width, columnCount, gap);
      setState((prev) =>
        prev.columnCount === columnCount &&
        prev.columnWidth === columnWidth &&
        prev.containerWidth === width
          ? prev
          : { columnCount, columnWidth, containerWidth: width }
      );
    };

    // Synchronous initial measure (useLayoutEffect) so the FIRST PAINT has
    // the real column count — an effect-time measure paints one huge column,
    // then visibly reflows to N. ResizeObserver handles subsequent changes
    // (and doesn't fire on observe in every environment — jsdom).
    update(el.clientWidth);

    const observer = new ResizeObserver((entries) => {
      const width = entries[0]?.contentRect.width ?? el.clientWidth;
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(() => update(width));
    });
    observer.observe(el);

    return () => {
      cancelAnimationFrame(frame);
      observer.disconnect();
    };
  }, [containerRef, minColumnWidth, gap, maxColumns]);

  return state;
}
