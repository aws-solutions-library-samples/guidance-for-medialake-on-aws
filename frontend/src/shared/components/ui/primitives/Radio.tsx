/**
 * Radio & RadioGroup — RAC wrappers with theme-aware Tailwind classes.
 *
 * Custom radio indicator (circle with filled dot).
 * Primary color when selected, surface border when unselected.
 *
 * Focus-visible ring appears only on keyboard navigation (not mouse click),
 * powered by RAC's built-in `isFocusVisible` render prop.
 */

import {
  RadioGroup as RACRadioGroup,
  Radio as RACRadio,
  type RadioGroupProps as RACRadioGroupProps,
  type RadioProps as RACRadioProps,
} from 'react-aria-components';
import React from 'react';
import { clsx } from 'clsx';

// Types

export type RadioProps = RACRadioProps;

export interface RadioGroupProps extends RACRadioGroupProps {
  label?: string;
}

// Radio

export function Radio({ children, className, ...props }: RadioProps) {
  return (
    <RACRadio
      {...props}
      className={(renderProps) =>
        clsx(
          'group inline-flex items-center gap-2 cursor-pointer',
          'text-sm text-[var(--color-text)]',
          renderProps.isDisabled && 'opacity-50 cursor-not-allowed',
          typeof className === 'function' ? className(renderProps) : className
        )
      }
    >
      {(renderProps) => (
        <>
          <span
            className={clsx(
              'flex h-5 w-5 shrink-0 items-center justify-center rounded-full border-2 transition-colors duration-200',
              renderProps.isSelected
                ? 'border-[var(--color-primary)]'
                : 'border-[var(--surface-border)]',
              renderProps.isFocusVisible &&
                'ring-2 ring-[var(--color-primary)] ring-offset-2 outline-none'
            )}
          >
            <span
              className={clsx(
                'h-2.5 w-2.5 rounded-full transition-transform duration-200',
                renderProps.isSelected ? 'bg-[var(--color-primary)] scale-100' : 'scale-0'
              )}
            />
          </span>
          {typeof children === 'function' ? children(renderProps) : children}
        </>
      )}
    </RACRadio>
  );
}

// RadioGroup

export function RadioGroup({ label, className, children, ...props }: RadioGroupProps) {
  return (
    <RACRadioGroup {...props} className={clsx('flex flex-col gap-2', className)}>
      {() => (
        <>
          {label && <span className="text-sm font-medium text-[var(--color-text)]">{label}</span>}
          {children as React.ReactNode}
        </>
      )}
    </RACRadioGroup>
  );
}
