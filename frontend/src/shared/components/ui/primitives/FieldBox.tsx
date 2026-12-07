/**
 * FieldBox — one parameter or fact in the node settings panel.
 *
 * A non-interactive container: label row, control, one help line, and the sunken
 * "follows from" fact lines under them. Boxes are never focusable and trap nothing;
 * only the controls inside them take focus. Metrics are fixed here, not left to
 * callers: radius 8, padding 8 px top and 12 px sides and bottom, and boxes sit 8 px
 * apart (use `FieldBoxStack`). `status` draws a 2 px ring in the warning tone (a
 * required value not set) or the danger tone (an error).
 *
 * Fact lines sit on the group card's fill behind a dotted edge, so they read as a
 * hole in the box. They are decoration: their words carry the meaning.
 */

import { clsx } from 'clsx';
import type { HTMLAttributes, ReactNode } from 'react';

export type FieldBoxStatus = 'missing' | 'error';

export interface FieldBoxProps extends Omit<HTMLAttributes<HTMLDivElement>, 'children'> {
  /** The label row: label, status chips, default and Use default, pin. */
  label?: ReactNode;
  /** The control, or a read-only fact's value. */
  children?: ReactNode;
  /** One help line (at most 90 characters by contract) and its More. */
  help?: ReactNode;
  /** Lines that follow from the value (derived values, port consequences, warnings). */
  facts?: ReactNode[];
  /** `missing`: warning ring. `error`: danger ring. */
  status?: FieldBoxStatus;
}

const statusRing: Record<FieldBoxStatus, string> = {
  missing: 'ring-2 ring-[var(--tier-warning-raw)]',
  error: 'ring-2 ring-[var(--tier-danger-raw)]',
};

export function FieldBox({
  label,
  children,
  help,
  facts,
  status,
  className,
  ...props
}: FieldBoxProps) {
  const shownFacts = (facts ?? []).filter((f) => f !== null && f !== undefined && f !== false);
  return (
    <div
      {...props}
      data-status={status}
      className={clsx(
        'flex flex-col gap-1.5 rounded-lg px-3 py-2',
        'border border-[var(--field-box-edge)] bg-[var(--field-box-bg)]',
        'shadow-[var(--field-box-shadow)]',
        status && statusRing[status],
        className
      )}
    >
      {label !== undefined && (
        <div data-slot="label-row" className="flex min-w-0 flex-wrap items-center gap-2">
          {label}
        </div>
      )}
      {children !== undefined && <div data-slot="control">{children}</div>}
      {help !== undefined && (
        <div data-slot="help" className="text-xs text-[var(--color-text-secondary)]">
          {help}
        </div>
      )}
      {shownFacts.length > 0 && (
        <ul data-slot="facts" className="flex flex-col gap-1">
          {shownFacts.map((fact, i) => (
            <li
              // Facts are a short list rebuilt from the value on every render, with no
              // identity of their own, so their position is their key.
              key={i}
              className={clsx(
                'rounded-[5px] border border-dotted border-[var(--field-box-edge)]',
                'bg-[var(--field-group-card)] px-2 py-1 text-xs text-[var(--color-text)]'
              )}
            >
              {fact}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

/** Vertical stack of FieldBoxes, 8 px apart. */
export function FieldBoxStack({ className, ...props }: HTMLAttributes<HTMLDivElement>) {
  return <div {...props} className={clsx('flex flex-col gap-1.5', className)} />;
}
