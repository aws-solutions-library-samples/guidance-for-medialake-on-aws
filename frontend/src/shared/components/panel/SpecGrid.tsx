/**
 * SpecGrid — Read-only label/value specification grid.
 *
 * Renders a semantic definition list (`<dl>`) of label/value pairs with
 * uppercase, muted labels and readable values. Empty values fall back to a
 * placeholder. Used for read-only metadata display inside panel sections.
 */

import { memo, useId, type ReactNode } from 'react';
import { clsx } from 'clsx';

export interface SpecGridItem {
  /** Row label (rendered uppercase) */
  label: string;
  /** Row value. Empty strings / nullish values render the placeholder. */
  value: ReactNode;
}

export interface SpecGridProps {
  /** Rows to render */
  items: SpecGridItem[];
  /** Placeholder shown when a value is empty. Defaults to an em dash. */
  placeholder?: string;
  /** Additional CSS classes for the container */
  className?: string;
}

/** A value is considered empty when it is null, undefined, or an empty/blank string. */
function isEmptyValue(value: ReactNode): boolean {
  return (
    value === null || value === undefined || (typeof value === 'string' && value.trim() === '')
  );
}

export const SpecGrid = memo(function SpecGrid({
  items,
  placeholder = '—',
  className,
}: SpecGridProps) {
  const baseId = useId();

  return (
    <dl className={clsx('flex flex-col', className)}>
      {items.map((item, index) => {
        const empty = isEmptyValue(item.value);
        const termId = `${baseId}-${index}`;
        return (
          <div
            key={termId}
            className="flex flex-col gap-0.5 py-2 border-b last:border-b-0 border-border/30"
          >
            <dt
              id={termId}
              className="text-[11px] font-semibold uppercase tracking-wide text-text-secondary"
            >
              {item.label}
            </dt>
            <dd
              aria-labelledby={termId}
              className={clsx(
                'text-sm break-words',
                empty ? 'italic text-text-secondary/50' : 'text-text'
              )}
            >
              {empty ? placeholder : item.value}
            </dd>
          </div>
        );
      })}
    </dl>
  );
});
