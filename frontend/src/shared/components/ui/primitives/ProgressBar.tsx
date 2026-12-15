/**
 * ProgressBar — RAC wrapper with theme-aware bar styling.
 *
 * Wraps RAC ProgressBar for determinate and indeterminate progress indication.
 * Renders a horizontal bar with optional label and percentage display.
 * Indeterminate mode shows an animated sliding bar.
 */

import {
  ProgressBar as RACProgressBar,
  Label,
  type ProgressBarProps as RACProgressBarProps,
} from 'react-aria-components';
import { clsx } from 'clsx';

// Types

export interface ProgressBarProps extends RACProgressBarProps {
  /** Optional label displayed above the progress bar. */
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
  'transition-all duration-300 motion-reduce:transition-none'
);

const indeterminateFillClasses = clsx(
  'h-full w-1/3 rounded-full',
  'bg-[var(--color-primary)]',
  'animate-[progress-indeterminate_1.5s_ease-in-out_infinite] motion-reduce:animate-none'
);

// ProgressBar

export function ProgressBar({ label, className, ...props }: ProgressBarProps) {
  return (
    <RACProgressBar
      {...props}
      className={(renderProps) =>
        clsx(
          'flex flex-col gap-1',
          typeof className === 'function' ? className(renderProps) : className
        )
      }
    >
      {({ percentage, isIndeterminate }) => (
        <>
          {label && (
            <div className="flex items-center justify-between">
              <Label className="text-sm font-medium text-[var(--color-text)]">{label}</Label>
              {!isIndeterminate && (
                <span className="text-sm tabular-nums text-[var(--color-text-secondary)]">
                  {Math.round(percentage ?? 0)}%
                </span>
              )}
            </div>
          )}
          <div className={trackClasses}>
            {isIndeterminate ? (
              <div className={indeterminateFillClasses} />
            ) : (
              <div className={fillClasses} style={{ width: `${percentage}%` }} />
            )}
          </div>
        </>
      )}
    </RACProgressBar>
  );
}
