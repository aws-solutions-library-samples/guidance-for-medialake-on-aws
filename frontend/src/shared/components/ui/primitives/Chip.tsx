/**
 * Chip — small label similar to Badge but with optional close button.
 *
 * Uses CSS variables for theme-aware colors. Supports dismissible behavior.
 */

import { type HTMLAttributes, type MouseEvent } from 'react';
import { clsx } from 'clsx';
import { useI18n } from '@/i18n';

// Types

export type ChipVariant =
  | 'default'
  | 'primary'
  | 'success'
  | 'warning'
  | 'danger'
  | 'soft'
  | 'accent';
export type ChipColor = 'default' | 'primary' | 'success' | 'warning' | 'danger' | 'accent';
export type ChipSize = 'sm' | 'md' | 'lg';

export interface ChipProps extends HTMLAttributes<HTMLSpanElement> {
  /** Color variant */
  variant?: ChipVariant;
  /** Color (alias for variant when both aren't needed) */
  color?: ChipColor;
  /** Size */
  size?: ChipSize;
  /** Show close button and fire onClose when clicked */
  onClose?: () => void;
  /**
   * Accessible name for the close button. Defaults to a generic "Remove".
   *
   * Supply it whenever several chips are on screen at once: the default leaves
   * every close button named identically, so a screen-reader user hears a list of
   * indistinguishable "Remove" buttons with no way to tell which chip each drops.
   */
  closeLabel?: string;
}

// Variant classes

const variantClasses: Record<string, string> = {
  default: 'bg-[var(--surface-bg)] text-[var(--color-text)] border-[var(--surface-border)]',
  primary:
    'bg-[var(--color-primary)]/15 text-[var(--color-primary)] border-[var(--color-primary)]/25',
  success: 'bg-status-success-bg text-status-success-text border-status-success-text/25',
  warning: 'bg-status-warning-bg text-status-warning-text border-status-warning-text/25',
  danger: 'bg-status-error-bg text-status-error-text border-status-error-text/25',
  soft: 'bg-[var(--surface-bg)] text-[var(--color-text-secondary)] border-[var(--surface-border)]',
  accent: 'bg-[var(--color-accent)]/15 text-[var(--color-accent)] border-[var(--color-accent)]/25',
};

const sizeClasses: Record<ChipSize, string> = {
  sm: 'px-2 py-0.5 text-xs',
  md: 'px-2.5 py-1 text-xs',
  lg: 'px-3 py-1.5 text-sm',
};

// Chip

export function Chip({
  variant = 'default',
  color,
  size = 'md',
  onClose,
  closeLabel,
  className,
  children,
  ...props
}: ChipProps) {
  const resolvedVariant = color ?? variant;
  const { t } = useI18n('common');
  const handleClose = (e: MouseEvent) => {
    e.stopPropagation();
    onClose?.();
  };

  return (
    <span
      className={clsx(
        'inline-flex items-center gap-1 font-medium rounded-full border',
        'transition-colors duration-200',
        sizeClasses[size],
        variantClasses[resolvedVariant] ?? variantClasses.default,
        className
      )}
      {...props}
    >
      {children}
      {onClose && (
        <button
          type="button"
          onClick={handleClose}
          className={clsx(
            'ml-0.5 inline-flex items-center justify-center',
            'w-3.5 h-3.5 rounded-full',
            'hover:bg-current/20 transition-colors',
            'focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-current'
          )}
          aria-label={closeLabel ?? t('ACTIONS.REMOVE')}
        >
          <svg
            className="w-2.5 h-2.5"
            fill="none"
            viewBox="0 0 24 24"
            stroke="currentColor"
            strokeWidth={2}
          >
            <path strokeLinecap="round" strokeLinejoin="round" d="M6 18L18 6M6 6l12 12" />
          </svg>
        </button>
      )}
    </span>
  );
}
