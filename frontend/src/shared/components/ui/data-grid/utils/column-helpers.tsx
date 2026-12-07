/**
 * Data Grid — column helpers.
 */

import { createColumnHelper } from '@tanstack/react-table';
import { cn, formatDate, formatTimestampFull } from '@/shared/utils';
import type { DataGridColumnMeta } from '../types';

/** Map column alignment to a Tailwind text-align class. */
export function alignClass(align: DataGridColumnMeta['align']): string {
  if (align === 'right') return 'text-right';
  if (align === 'center') return 'text-center';
  return 'text-left';
}

/** Thin wrapper over TanStack's helper so consumers get a single import surface. */
/**
 * The minimum width the non-virtualized `<table>` needs so a `minmax(<min>, …)` column keeps
 * its minimum.
 *
 * The virtualized body lays columns out on CSS grid tracks, where `minmax(14rem, 2fr)` is
 * honoured. The table body cannot: `width: minmax(...)` is not a valid `width`, so the
 * browser drops it and the column becomes an unsized column sharing whatever the sized
 * columns leave. On a phone the sized columns alone exceed the viewport, so that share is
 * ZERO — the identifying first column vanished and text in the others wrapped one
 * character per line. Giving the table a `min-width` of every sized column plus every
 * declared minimum makes it overflow instead, and `.dg-scroll` scrolls it horizontally.
 *
 * Returns `undefined` unless some column declares a non-zero `minmax` minimum, so a grid
 * that never asked for one keeps its current layout.
 */
export function tableMinWidth(widths: Array<number | string | undefined>): string | undefined {
  const parts: string[] = [];
  let hasMinimum = false;
  for (const width of widths) {
    if (typeof width === 'number') {
      parts.push(`${width}px`);
      continue;
    }
    if (typeof width !== 'string') continue;
    const match = /^minmax\(\s*([^,]+?)\s*,/.exec(width);
    if (match) {
      const min = match[1];
      if (min !== '0' && min !== '0px' && !min.endsWith('%')) {
        parts.push(min);
        hasMinimum = true;
      }
      continue;
    }
    // A plain length is a fixed column; a percentage is relative to the table itself.
    if (!width.endsWith('%')) parts.push(width);
  }
  return hasMinimum ? `calc(${parts.join(' + ')})` : undefined;
}

export function createDataGridColumnHelper<TRow>() {
  return createColumnHelper<TRow>();
}

/**
 * A date cell: the short date on screen, the exact moment on hover.
 *
 * Two things every grid was doing by hand, one of which most were not doing at all:
 *
 * * `whitespace-nowrap`, because a date wraps to "Aug 10," / "2026" as soon as its
 *   column narrows, which reads as a defect and inflates the row height.
 * * a `title` with seconds AND the viewer's timezone. Every timestamp on the wire is
 *   UTC, so a bare "Aug 22, 2026" cannot tell you whether a near-midnight row is
 *   yours or the server's, and two events on the same day are indistinguishable.
 *
 * A render function rather than a component: this module exports column utilities,
 * and defining a component here would make react-refresh treat the whole file as a
 * component module and warn about every other export.
 *
 * For a cell whose VISIBLE text is not a plain short date (a relative time, or a
 * date-with-time), keep its own rendering and pass `formatTimestampFull(value)` as
 * the title directly — the tooltip is the part worth sharing, not the format.
 *
 * `className` exists because font size is the caller's call: the settings grids run
 * their timestamps at `text-xs`, the workflows ones at the inherited size, and this
 * helper is not the right place to settle that.
 */
export function renderDateCell(value?: string | number | Date | null, className?: string) {
  // Not `!value`: a numeric 0 is the Unix epoch, a real instant, and would have
  // rendered as "no date". Only nullish or an empty string means absent.
  if (value === null || value === undefined || value === '')
    return <span className={cn('text-text-secondary', className)}>—</span>;
  return (
    <span
      className={cn('whitespace-nowrap text-text-secondary', className)}
      title={formatTimestampFull(value)}
    >
      {formatDate(value)}
    </span>
  );
}
