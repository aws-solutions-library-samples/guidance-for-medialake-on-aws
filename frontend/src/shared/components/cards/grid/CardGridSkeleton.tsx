/**
 * CardGridSkeleton — column-aware loading skeleton for card grids.
 *
 * Mirrors the grid's column math so the skeleton layout matches the
 * loaded grid (no reflow jank when data arrives).
 */

import { useRef } from 'react';
import { CardSkeleton } from '../CardSkeleton';
import { useCardConfig } from '../context/CardConfigContext';
import { useGridColumns } from './useGridColumns';
import { MIN_COLUMN_WIDTHS, COMPACT_MIN_WIDTHS, GRID_GAP, MAX_COLUMNS } from './constants';

export interface CardGridSkeletonProps {
  /** How many skeleton cards to render (default: 2 rows worth). */
  count?: number;
  variant?: 'full' | 'compact';
  className?: string;
}

export function CardGridSkeleton({ count, variant = 'full', className }: CardGridSkeletonProps) {
  const config = useCardConfig();
  const containerRef = useRef<HTMLDivElement | null>(null);

  const minColumnWidth =
    variant === 'compact' ? COMPACT_MIN_WIDTHS[config.size] : MIN_COLUMN_WIDTHS[config.size];
  const { columnCount } = useGridColumns(containerRef, { minColumnWidth });

  const skeletonCount = count ?? columnCount * 2;

  return (
    <div
      ref={containerRef}
      className={className}
      style={{
        display: 'grid',
        gridTemplateColumns: `repeat(${columnCount}, minmax(0, 1fr))`,
        gap: GRID_GAP,
      }}
      aria-hidden="true"
      data-testid="card-grid-skeleton"
    >
      {Array.from({ length: Math.min(skeletonCount, columnCount * MAX_COLUMNS) }, (_, i) => (
        <CardSkeleton
          key={i}
          variant={variant === 'compact' ? 'compact-asset' : 'asset'}
          size={config.size}
        />
      ))}
    </div>
  );
}
