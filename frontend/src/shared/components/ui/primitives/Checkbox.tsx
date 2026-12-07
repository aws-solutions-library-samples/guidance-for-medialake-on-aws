/**
 * Checkbox & CheckboxGroup — RAC wrappers with theme-aware Tailwind classes.
 *
 * Custom checkbox indicator (box with checkmark SVG).
 * Primary color when checked, surface border when unchecked.
 *
 * Focus-visible ring appears only on keyboard navigation (not mouse click),
 * powered by RAC's built-in `isFocusVisible` render prop.
 */

import {
  Checkbox as RACCheckbox,
  CheckboxGroup as RACCheckboxGroup,
  type CheckboxProps as RACCheckboxProps,
  type CheckboxGroupProps as RACCheckboxGroupProps,
} from 'react-aria-components';
import React from 'react';
import { clsx } from 'clsx';

// Types

export type CheckboxProps = RACCheckboxProps;

export interface CheckboxGroupProps extends RACCheckboxGroupProps {
  label?: string;
}

// Checkmark SVG

function CheckmarkIcon({ className }: { className?: string }) {
  return (
    <svg
      viewBox="0 0 14 14"
      fill="none"
      className={clsx('h-3.5 w-3.5', className)}
      aria-hidden="true"
    >
      <path
        d="M3 7.5L5.5 10L11 4"
        stroke="currentColor"
        strokeWidth={2}
        strokeLinecap="round"
        strokeLinejoin="round"
      />
    </svg>
  );
}

// Mouse activation repair

/**
 * Restore label→input activation for mouse clicks.
 *
 * React Aria's `useToggle` deliberately cancels the `<label>`'s default click
 * behaviour (`labelProps.onClick: (e) => e.preventDefault()`) because it intends to
 * toggle from its own `usePress`. In this app that press does not fire for mouse
 * input, so the cancelled activation is never replaced: the hidden `<input>` receives
 * no click, `onChange` never runs, and the box simply does not tick. Keyboard is
 * unaffected — Space acts on the focused input directly, which is why this looked
 * like a styling problem rather than a dead control.
 *
 * Verified in Chrome by patching `Event.prototype.preventDefault` to capture a stack:
 * the cancelling frame is react-aria's own, and `input.click()` drives the full chain
 * (change → onChange → selection → bulk bar) correctly.
 *
 * THE GUARD MATTERS. Forwarding unconditionally would double-toggle anywhere the
 * native path still works — notably jsdom, where `user-event` does perform the
 * activation, so every checkbox test would silently net to zero. Instead this checks
 * on the next microtask whether the input's `checked` actually moved: the browser
 * flips that synchronously during activation, before React re-renders. Unchanged means
 * activation really was suppressed, and only then do we forward. So the repair is
 * inert wherever it is not needed, including if a future react-aria release fixes this.
 */
function forwardSuppressedActivation(event: React.MouseEvent<Element>) {
  const input = event.currentTarget.querySelector<HTMLInputElement>('input[type="checkbox"]');
  // A click whose target IS the input (keyboard Space, or a real activation that got
  // through) has already been handled by the browser.
  if (!input || input.disabled || event.target === input) return;

  const wasChecked = input.checked;
  queueMicrotask(() => {
    if (input.isConnected && input.checked === wasChecked) input.click();
  });
}

// Checkbox

export function Checkbox({ children, className, ...props }: CheckboxProps) {
  return (
    <RACCheckbox
      {...props}
      onClick={forwardSuppressedActivation}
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
              'flex h-5 w-5 shrink-0 items-center justify-center rounded border transition-colors duration-200',
              renderProps.isSelected
                ? 'bg-[var(--color-primary)] border-[var(--color-primary)] text-text-on-primary'
                : 'bg-[var(--surface-bg)] border-[var(--surface-border)]',
              renderProps.isIndeterminate &&
                'bg-[var(--color-primary)] border-[var(--color-primary)] text-text-on-primary',
              renderProps.isFocusVisible &&
                'ring-2 ring-[var(--color-primary)] ring-offset-2 outline-none'
            )}
          >
            {renderProps.isSelected && <CheckmarkIcon />}
            {renderProps.isIndeterminate && <span className="h-0.5 w-2.5 bg-current rounded" />}
          </span>
          {typeof children === 'function' ? children(renderProps) : children}
        </>
      )}
    </RACCheckbox>
  );
}

// CheckboxGroup

export function CheckboxGroup({ label, className, children, ...props }: CheckboxGroupProps) {
  return (
    <RACCheckboxGroup {...props} className={clsx('flex flex-col gap-2', className)}>
      {() => (
        <>
          {label && <span className="text-sm font-medium text-[var(--color-text)]">{label}</span>}
          {children as React.ReactNode}
        </>
      )}
    </RACCheckboxGroup>
  );
}
