/**
 * The Entities surface's loading state.
 *
 * ## Why a skeleton and not a text line
 *
 * The surface once rendered `<p>{t('LOADING')}</p>` centred in a 12-unit box. The box is a
 * different height from the grid that replaces it — so the page reflows the moment data lands,
 * which on a slow connection is the most visible thing the surface does. A skeleton whose
 * shape MATCHES the card grid is the fix.
 *
 * ## It reads the card PREFERENCES, because the card's shape is no longer fixed
 *
 * The media box was hardcoded `aspect-video` here, which was true when the card was 16:9 and
 * silently false afterwards: the card is `square` by default now and the Appearance dropdown
 * can make it portrait or landscape at will. A skeleton that guesses the aspect is a skeleton
 * that reflows, so this reads {@link useAspectRatio} and paints the ratio through the SAME
 * {@link ASPECT_RATIO_CSS} `CardMedia` uses — one map, so the two cannot drift.
 *
 * The store selectors are used directly rather than `useCardConfig()` because this component
 * stands in FOR the grid: it renders in the loading branch, outside the `CardConfigProvider`,
 * so there is no context to read. The values are the same ones that provider would serve.
 *
 * ## Why not `CardGridSkeleton`
 *
 * `shared/components/cards/grid/CardGridSkeleton` is column-aware and would be the obvious
 * reuse, but it requires a `CardConfigProvider` and emits only `asset` / `compact-asset`
 * variants. Adding an `entity-presentation` variant to `CardSkeleton` for one caller would put
 * a second definition of this card's shape in a file that knows nothing about it; when the
 * card's layout changes, the two would drift and the drift would look like a flash of the
 * wrong layout. This lives beside the card it imitates.
 *
 * The columns are COMPUTED with the grid's own `useGridColumns`, not mirrored from Tailwind
 * breakpoint classes. Classes cannot agree with the grid: it derives its column count from its
 * measured width against `MIN_COLUMN_WIDTHS`, so a fixed `xl:grid-cols-4` drew 4 columns where
 * the grid drew 5 — measured — and the page shifted sideways as data landed even after
 * the aspect matched.
 */

import { useRef } from 'react';
import { clsx } from 'clsx';

import { Skeleton } from '@/shared/components/ui/primitives';
import { ASPECT_RATIO_CSS } from '@/shared/components/cards/tokens';
import { useGridColumns } from '@/shared/components/cards/grid/useGridColumns';
import { GRID_GAP, MIN_COLUMN_WIDTHS } from '@/shared/components/cards/grid/constants';
import { useAspectRatio, useCardSize, useShowMetadata } from '@/stores/cardPreferencesStore';

/** How many summary rows the card shows by default — `MAX_SUMMARY_COLUMNS`. */
const SUMMARY_ROWS = 3;

export interface EntitiesGridSkeletonProps {
  /** How many card shapes to draw. Roughly two viewport rows at xl. */
  cards?: number;
  'data-testid'?: string;
}

export function EntitiesGridSkeleton({
  cards = 8,
  'data-testid': testId = 'entities-grid-skeleton',
}: EntitiesGridSkeletonProps) {
  const aspectRatio = useAspectRatio();
  const showMetadata = useShowMetadata();
  const cardSize = useCardSize();
  const containerRef = useRef<HTMLDivElement | null>(null);
  // The SAME column computation `VirtualCardGrid` runs, from the same minimum width — so the
  // skeleton lays out in the same number of columns the grid will. Tailwind breakpoint classes
  // could never agree with it: the grid derives columns from its measured width, not from
  // breakpoints, so a fixed `xl:grid-cols-4` was 4 columns where the grid drew 5, and the page
  // shifted sideways as data landed even once the aspect matched.
  const { columnCount } = useGridColumns(containerRef, {
    minColumnWidth: MIN_COLUMN_WIDTHS[cardSize],
  });

  return (
    // The shapes are decoration (`aria-hidden`). The fact that something is loading is
    // announced ONCE, as `sr-only` text, by the CALLER — this component deliberately owns no
    // live region, so two of them can never both announce.
    <div
      ref={containerRef}
      data-testid={testId}
      aria-hidden="true"
      style={{
        display: 'grid',
        gridTemplateColumns: `repeat(${columnCount}, minmax(0, 1fr))`,
        gap: GRID_GAP,
      }}
    >
      {Array.from({ length: cards }, (_, cardIndex) => (
        <div
          key={cardIndex}
          data-testid={`${testId}-card`}
          className={clsx(
            'flex flex-col overflow-hidden rounded-xl border',
            'bg-[var(--surface-bg)] border-[var(--surface-border)]'
          )}
        >
          {/* Edge-to-edge media at whatever aspect the card is CURRENTLY set to — the block
              that dominates the cell, so getting its aspect right is most of what stops the
              reflow. */}
          <Skeleton
            variant="rectangular"
            className="w-full"
            style={{ aspectRatio: ASPECT_RATIO_CSS[aspectRatio] }}
            data-testid={`${testId}-media`}
          />

          {/* Metadata, absent when the card's is. The skeleton draws the densest
              expected anatomy as a stable loading approximation, but its box is
              intrinsic just like the card that replaces it. */}
          {showMetadata && (
            <div className="flex flex-col gap-1 p-2.5" data-testid={`${testId}-metadata`}>
              {/* Title + verification badge, with two text strokes to approximate
                  a long clamped title without reserving that space in real cards. */}
              <div className="flex items-start justify-between gap-2">
                <div className="flex min-w-0 flex-1 flex-col gap-1">
                  <Skeleton variant="text" width="60%" />
                  <Skeleton variant="text" width="35%" />
                </div>
                <Skeleton variant="rectangular" width="56px" height="18px" />
              </div>
              {/* Subtitle. */}
              <Skeleton variant="text" width="40%" />
              {/* Summary rows — label BESIDE value, stacked. The card renders a flex
                  `<dt>`/`<dd>` pair per row; this was a 3-column grid, which is what the
                  card looked like two revisions ago. */}
              {Array.from({ length: SUMMARY_ROWS }, (_, rowIndex) => (
                <div key={rowIndex} className="flex items-baseline gap-1.5">
                  <Skeleton variant="text" width="35%" className="h-3" />
                  <Skeleton variant="text" width="45%" className="h-3" />
                </div>
              ))}
            </div>
          )}

          {/* The action bar. `alwaysVisible` on the card, so it is always part of the card's
              height and has to be part of the skeleton's too. */}
          <div
            className="mt-auto flex items-center justify-center border-t border-[var(--surface-border)] p-2"
            data-testid={`${testId}-actions`}
          >
            <Skeleton variant="text" width="30%" className="h-4" />
          </div>
        </div>
      ))}
    </div>
  );
}
