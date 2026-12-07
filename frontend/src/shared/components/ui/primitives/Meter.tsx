/**
 * Meter — RAC wrapper with theme-aware bar styling.
 *
 * Wraps RAC Meter to display a known quantity within a range (e.g., disk usage,
 * relevance score). Renders a horizontal bar with optional label and value display.
 * The fill uses the primary color CSS variable.
 */

import { Meter as RACMeter, Label, type MeterProps as RACMeterProps } from 'react-aria-components';
import { clsx } from 'clsx';

// Types

export interface MeterProps extends RACMeterProps {
  /** Optional label displayed above the meter. */
  label?: string;
}

// Class constants

const trackClasses = clsx(
  'w-full h-2 rounded-full',
  'bg-[var(--surface-bg)] border border-[var(--surface-border)]',
  'overflow-hidden'
);

const fillClasses = clsx(
  'h-full rounded-full',
  'bg-[var(--color-primary)]',
  'transition-all duration-300'
);

// Meter

export function Meter({ label, className, ...props }: MeterProps) {
  return (
    <RACMeter
      {...props}
      className={(renderProps) =>
        clsx(
          'flex flex-col gap-1',
          typeof className === 'function' ? className(renderProps) : className
        )
      }
    >
      {({ percentage }) => (
        <>
          {label && (
            <div className="flex items-center justify-between">
              <Label className="text-sm font-medium text-[var(--color-text)]">{label}</Label>
              <span className="text-sm tabular-nums text-[var(--color-text-secondary)]">
                {Math.round(percentage)}%
              </span>
            </div>
          )}
          <div className={trackClasses}>
            <div className={fillClasses} style={{ width: `${percentage}%` }} />
          </div>
        </>
      )}
    </RACMeter>
  );
}
