/**
 * ToggleButton & ToggleButtonGroup — RAC wrappers with theme-aware Tailwind classes.
 *
 * ToggleButton wraps RAC ToggleButton with variant/size props similar to Button.
 * When selected, it uses the primary background; when unselected, it uses the
 * surface background. ToggleButtonGroup is a simple flex container for grouping.
 *
 * Focus-visible ring appears only on keyboard navigation (not mouse click),
 * powered by RAC's built-in `isFocusVisible` render prop.
 */

import {
  ToggleButton as RACToggleButton,
  type ToggleButtonProps as RACToggleButtonProps,
} from 'react-aria-components';
import { clsx } from 'clsx';
import { cn } from '@/shared/utils/cn';
import type { ReactNode } from 'react';

// Types

export interface ToggleButtonProps extends RACToggleButtonProps {
  variant?: 'default' | 'primary';
  size?: 'sm' | 'md' | 'lg';
}

export interface ToggleButtonGroupProps {
  children: ReactNode;
  className?: string;
}

// Class maps

const sizeClasses: Record<NonNullable<ToggleButtonProps['size']>, string> = {
  sm: 'px-3 py-1.5 text-sm',
  md: 'px-4 py-2 text-sm',
  lg: 'px-6 py-3 text-base',
};

const focusRing =
  'focus-visible:ring-2 focus-visible:ring-[var(--color-primary)] focus-visible:ring-offset-2 focus-visible:outline-none';

const disabledClasses = 'disabled:opacity-50 disabled:cursor-not-allowed';

const baseClasses = clsx(
  'inline-flex items-center justify-center gap-2',
  'rounded-xl font-medium',
  'transition-all duration-300',
  'cursor-pointer',
  focusRing,
  disabledClasses
);

// ToggleButton

export function ToggleButton({ size = 'md', className, ...props }: ToggleButtonProps) {
  return (
    <RACToggleButton
      {...props}
      className={(renderProps) => {
        const { isFocusVisible, isHovered, isPressed, isDisabled, isSelected } = renderProps;

        const selectedClasses = isSelected
          ? clsx('bg-[var(--color-primary)] border border-transparent', 'text-text-on-primary')
          : clsx(
              'bg-[var(--surface-bg)] border border-[var(--surface-border)]',
              'text-[var(--color-text)]',
              'hover:bg-[var(--surface-bg-hover)] hover:border-[var(--surface-border-hover)]'
            );

        // `cn` so a caller's className overrides the size padding rather than racing it.
        const computed = cn(
          baseClasses,
          sizeClasses[size],
          selectedClasses,
          isPressed && 'scale-[0.97]',
          isHovered && !isDisabled && '-translate-y-0.5',
          isFocusVisible && 'ring-2 ring-[var(--color-primary)] ring-offset-2 outline-none',
          typeof className === 'function' ? className(renderProps) : className
        );

        return computed;
      }}
    />
  );
}

// ToggleButtonGroup

export function ToggleButtonGroup({ children, className }: ToggleButtonGroupProps) {
  return <div className={clsx('flex items-center gap-2', className)}>{children}</div>;
}
