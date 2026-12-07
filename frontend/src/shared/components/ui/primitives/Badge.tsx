/**
 * Badge — small label with color variants for status indicators.
 *
 * Uses CSS variables for theme-aware colors. No glass/solid branching.
 */

import { type HTMLAttributes } from 'react';
import { clsx } from 'clsx';

// Types

export type BadgeVariant = 'default' | 'primary' | 'success' | 'warning' | 'danger';

export interface BadgeProps extends HTMLAttributes<HTMLSpanElement> {
  /** Color variant */
  variant?: BadgeVariant;
}

// Variant classes

const variantClasses: Record<BadgeVariant, string> = {
  default: 'bg-[var(--surface-bg)] text-[var(--color-text)] border-[var(--surface-border)]',
  primary:
    'bg-[var(--color-primary)]/15 text-[var(--color-primary)] border-[var(--color-primary)]/25',
  success: 'bg-status-success-bg text-status-success-text border-status-success-text/25',
  warning: 'bg-status-warning-bg text-status-warning-text border-status-warning-text/25',
  danger: 'bg-status-error-bg text-status-error-text border-status-error-text/25',
};

// Badge

export function Badge({ variant = 'default', className, ...props }: BadgeProps) {
  return (
    <span
      className={clsx(
        'inline-flex items-center px-2 py-0.5 text-xs font-medium rounded-full border',
        'transition-colors duration-200',
        variantClasses[variant],
        className
      )}
      {...props}
    />
  );
}
