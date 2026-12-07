/**
 * Spinner — CSS-only spinning animation with size variants.
 *
 * Uses primary color from CSS variables. No JavaScript animation.
 */

import { type HTMLAttributes } from 'react';
import { clsx } from 'clsx';

// Types

export type SpinnerSize = 'sm' | 'md' | 'lg';

export interface SpinnerProps extends HTMLAttributes<HTMLDivElement> {
  /** Display size */
  size?: SpinnerSize;
  /** Accessible label */
  label?: string;
}

// Size classes

const sizeClasses: Record<SpinnerSize, string> = {
  sm: 'w-4 h-4 border-2',
  md: 'w-6 h-6 border-2',
  lg: 'w-10 h-10 border-3',
};

// Spinner

export function Spinner({ size = 'md', label = 'Loading', className, ...props }: SpinnerProps) {
  return (
    <div
      role="status"
      aria-label={label}
      className={clsx(
        'inline-block rounded-full animate-spin',
        'border-[var(--color-primary)] border-t-transparent',
        sizeClasses[size],
        className
      )}
      {...props}
    >
      <span className="sr-only">{label}</span>
    </div>
  );
}
