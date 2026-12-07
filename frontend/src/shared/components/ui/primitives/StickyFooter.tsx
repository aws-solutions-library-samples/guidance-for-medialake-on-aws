/**
 * StickyFooter — the action bar at the bottom of a self-scrolling dialog.
 *
 * Stays in view while the body scrolls. An optional `summary` slot sits above the
 * actions (the node settings panel's error summary goes there, so it is next to
 * the Save that produced it). Actions are right-aligned; a `start` slot holds an
 * action that belongs on the left (Revert N changes).
 */

import { clsx } from 'clsx';
import type { ReactNode } from 'react';

export interface StickyFooterProps {
  /** Actions, right-aligned. */
  children: ReactNode;
  /** Left-aligned content in the action row. */
  start?: ReactNode;
  /** Shown above the action row, full width. */
  summary?: ReactNode;
  className?: string;
}

export function StickyFooter({ children, start, summary, className }: StickyFooterProps) {
  return (
    <div
      className={clsx(
        'sticky bottom-0 z-10 shrink-0',
        'border-t border-[var(--field-box-edge)] bg-[var(--surface-bg)]',
        className
      )}
    >
      {summary !== undefined && summary !== null && summary !== false && (
        <div data-slot="summary" className="px-4 pt-3">
          {summary}
        </div>
      )}
      <div className="flex items-center gap-2 px-4 py-3">
        {start !== undefined && <div className="mr-auto flex items-center gap-2">{start}</div>}
        <div className="ml-auto flex items-center gap-2">{children}</div>
      </div>
    </div>
  );
}
