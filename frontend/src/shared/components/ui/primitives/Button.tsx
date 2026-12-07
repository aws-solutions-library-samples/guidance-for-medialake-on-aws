/**
 * Button & ButtonGroup — RAC wrappers with theme-aware Tailwind classes.
 *
 * Exposes a `variant`/`size`/`onPress`/`isDisabled` prop API on top of
 * React Aria Components.
 *
 * Focus-visible ring appears only on keyboard navigation (not mouse click),
 * powered by RAC's built-in `isFocusVisible` render prop.
 */

import type { Ref } from 'react';
import { Button as RACButton, type ButtonProps as RACButtonProps } from 'react-aria-components';
import { clsx } from 'clsx';
import type { ReactNode } from 'react';
import { cn } from '@/shared/utils/cn';

// Types

export interface ButtonProps extends RACButtonProps {
  /**
   * `unstyled` opts out of ALL base/size/variant classes (keeping only the
   * focus ring, disabled state, and press feedback) — for fully custom
   * pressable elements like node face chips that still need RAC press/aria
   * wiring (e.g. as a DialogTrigger target) without the button chrome.
   */
  variant?: 'default' | 'primary' | 'danger' | 'ghost' | 'outline' | 'secondary' | 'unstyled';
  size?: 'sm' | 'md' | 'lg' | 'icon';
  /** Render as icon-only button (square aspect ratio) */
  isIconOnly?: boolean;
  /** The underlying button element (React 19 ref-as-prop; forwarded to RAC). */
  ref?: Ref<HTMLButtonElement>;
}

export interface ButtonGroupProps {
  children: ReactNode;
  className?: string;
}

// Class maps

const sizeClasses: Record<NonNullable<ButtonProps['size']>, string> = {
  sm: 'px-3 py-1.5 text-sm',
  md: 'px-4 py-2 text-sm',
  lg: 'px-6 py-3 text-base',
  icon: 'p-0 w-10 h-10 min-w-10',
};

/**
 * Square dimensions for `isIconOnly`, keyed by the caller's `size`.
 *
 * `isIconOnly` used to collapse to a single 40px square regardless of `size`,
 * which made the prop silently inert: sixteen call sites across the app asked for
 * `size="sm"` and got 40px anyway. In a dense table that one button then set the
 * row height — a data-grid row is `max(cell height) + border`, and a 40px button
 * inside 6px padding is 52px, taller than any text or chip cell.
 *
 * 32px at `sm` clears WCAG 2.2 SC 2.5.8 (Target Size Minimum, 24×24). It does not
 * reach SC 2.5.5's 44×44 AAA target, but neither did 40px, so no met criterion
 * regresses. `md` keeps the previous 40px and remains the default.
 */
const iconSizeClasses: Record<NonNullable<ButtonProps['size']>, string> = {
  sm: 'p-0 w-8 h-8 min-w-8',
  md: 'p-0 w-10 h-10 min-w-10',
  lg: 'p-0 w-12 h-12 min-w-12',
  icon: 'p-0 w-10 h-10 min-w-10',
};

const variantBase: Record<NonNullable<ButtonProps['variant']>, string> = {
  default: clsx(
    'bg-[var(--surface-bg)] border border-[var(--surface-border)]',
    'text-[var(--color-text)]',
    'hover:bg-[var(--surface-bg-hover)] hover:border-[var(--surface-border-hover)]'
  ),
  primary: clsx(
    'bg-[var(--color-primary)] border border-transparent',
    'text-text-on-primary',
    // Solid derived hover/active — opacity hover reveals the animated glass
    // background through the fill and reduces text contrast.
    'hover:bg-[var(--color-primary-hover,var(--color-primary))]',
    'active:bg-[var(--color-primary-active,var(--color-primary))]'
  ),
  // Tonal secondary: primary-tinted fill + AA-safe primary text. The old
  // `--color-secondary`-as-text treatment failed contrast on several themes.
  secondary: clsx(
    'bg-[var(--color-primary-subtle,var(--color-primary))] border border-transparent',
    'text-[var(--color-primary-text,var(--color-primary))]',
    'hover:bg-[var(--color-primary-subtle-hover,var(--color-primary-subtle))]'
  ),
  danger: clsx(
    'bg-danger border border-transparent',
    'text-[var(--color-text-on-danger,#ffffff)]',
    'hover:bg-[var(--color-danger-hover,var(--color-danger))]'
  ),
  ghost: clsx(
    'bg-transparent border border-transparent',
    'text-[var(--color-text)]',
    'hover:bg-[var(--surface-bg)]'
  ),
  outline: clsx(
    'bg-transparent border border-[var(--surface-border)]',
    'text-[var(--color-text)]',
    'hover:bg-[var(--surface-bg)]'
  ),
  // Handled by an early return in the component — entry satisfies the Record.
  unstyled: '',
};

const focusRing =
  'focus-visible:ring-2 focus-visible:ring-[var(--color-focus-ring,var(--color-primary))] focus-visible:ring-offset-2 focus-visible:outline-none';

const disabledClasses = 'disabled:opacity-50 disabled:cursor-not-allowed';

const baseClasses = clsx(
  'inline-flex items-center justify-center gap-2',
  'rounded-xl font-medium',
  'transition-[transform,background-color,border-color,box-shadow,opacity] duration-300',
  'cursor-pointer',
  focusRing,
  disabledClasses
);

// Button

export function Button({
  variant = 'default',
  size = 'md',
  isIconOnly,
  className,
  ...props
}: ButtonProps) {
  // Icon-only buttons are square and sized from the SAME `size` prop rather than
  // collapsing to one fixed square, so `size="sm" isIconOnly` is honoured.
  const sizeClass = isIconOnly ? iconSizeClasses[size] : sizeClasses[size];
  return (
    <RACButton
      {...props}
      className={(renderProps) => {
        const { isFocusVisible, isHovered, isPressed, isDisabled } = renderProps;

        if (variant === 'unstyled') {
          return cn(
            focusRing,
            disabledClasses,
            isPressed && 'scale-[0.97]',
            typeof className === 'function' ? className(renderProps) : className
          );
        }

        // cn (clsx + tailwind-merge) so a caller's conflicting utility
        // (e.g. `p-0` vs the size map's `px-3 py-1.5`) actually wins instead
        // of losing to stylesheet order. Callers relying on the old no-op
        // behaviour were audited when this was introduced.
        const computed = cn(
          baseClasses,
          sizeClass,
          variantBase[variant],
          isPressed && 'scale-[0.97]',
          isHovered && !isDisabled && '-translate-y-0.5',
          isFocusVisible &&
            'ring-2 ring-[var(--color-focus-ring,var(--color-primary))] ring-offset-2 outline-none',
          typeof className === 'function' ? className(renderProps) : className
        );

        return computed;
      }}
    />
  );
}

// ButtonGroup

export function ButtonGroup({ children, className }: ButtonGroupProps) {
  return <div className={clsx('flex items-center gap-2', className)}>{children}</div>;
}
