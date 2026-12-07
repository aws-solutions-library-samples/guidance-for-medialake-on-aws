/**
 * WidgetContentGrid — multi-row horizontal-fill layout for widget content.
 *
 * Determines the number of visible rows from the widget's available height,
 * fills each row left-to-right, then scrolls horizontally when all rows are
 * occupied. No vertical scroll inside widgets.
 *
 * Usage:
 *   <WidgetContentGrid cardHeight={120} gap={12}>
 *     {items.map(item => <Card key={item.id} ... />)}
 *   </WidgetContentGrid>
 */

import { useRef, useState, useEffect, Children, type ReactNode } from 'react';
import { clsx } from 'clsx';

/** Inner grid padding (px, applied on all four sides). */
const PADDING = 16;

/**
 * Minimum/maximum column width (px).
 *
 * The minimum is dictated by the Omakase `media-controller` on video/audio
 * cards, which its own shadow-DOM stylesheet holds at 160px. Narrower cells
 * clipped the player's right-edge controls (mute button, time readout) against
 * the media box's `overflow-hidden`. See COMPACT_MIN_WIDTHS in
 * `cards/grid/constants.ts` for the same floor on the asset grids.
 */
const COL_MIN = 176;
const COL_MAX = 220;

interface WidgetContentGridProps {
  children: ReactNode;
  cardHeight: number;
  gap?: number;
  className?: string;
}

export function WidgetContentGrid({
  children,
  cardHeight,
  gap = 12,
  className,
}: WidgetContentGridProps) {
  const containerRef = useRef<HTMLDivElement>(null);
  const [rowCount, setRowCount] = useState(1);

  useEffect(() => {
    const el = containerRef.current;
    if (!el) return;

    const observer = new ResizeObserver((entries) => {
      for (const entry of entries) {
        // Subtract the grid's own vertical padding: the observed height is the
        // OUTER box, but rows are laid out inside the padded content box. Using
        // the full height here over-counted rows by one whenever the leftover
        // space was between (available - padding) and available — the extra row
        // was then clipped by `overflow-hidden`, which is what cut off the
        // bottom row of Recently Ingested at two rows.
        const height = entry.contentRect.height - PADDING * 2;
        const rows = Math.max(1, Math.floor((height + gap) / (cardHeight + gap)));
        setRowCount(rows);
      }
    });

    observer.observe(el);
    return () => observer.disconnect();
  }, [cardHeight, gap]);

  const items = Children.toArray(children);

  return (
    <div ref={containerRef} className={clsx('h-full overflow-hidden', className)}>
      <div
        className="h-full grid overflow-x-auto overflow-y-hidden widget-scrollbar-visible"
        style={{
          // `minmax(0, …)` lets a row shrink instead of overflowing when the
          // widget is sized below one full card (its minimum height), so the
          // content degrades gracefully rather than being cut.
          gridTemplateRows: `repeat(${rowCount}, minmax(0, ${cardHeight}px))`,
          gridAutoColumns: `minmax(${COL_MIN}px, ${COL_MAX}px)`,
          gridAutoFlow: 'column',
          gap: `${gap}px`,
          padding: `${PADDING}px`,
        }}
      >
        {items}
      </div>
    </div>
  );
}
