/**
 * NumberField & Stepper — RAC NumberField wrappers.
 *
 * RAC owns the behaviour: typing, Arrow Up/Down to step, Page Up/Down, Home/End to
 * the bounds, clamping to `minValue`/`maxValue` on blur, locale-aware parsing and
 * formatting, and localized names for the increment and decrement buttons.
 *
 * - `NumberField`: an input with an optional unit suffix (`s`, `MB`) shown after
 *   the value. The unit is part of the field's description, not of its value, so
 *   it is announced without being typed or parsed.
 * - `Stepper`: − value + for a small integer range (Retries, 0–5). The buttons
 *   disable themselves at the bounds.
 *
 * Neither renders its own label unless `label` is given: inside a parameter box the
 * box's label row names the control (pass `aria-labelledby`).
 */

import {
  NumberField as RACNumberField,
  Group,
  Input as RACInput,
  Button as RACButton,
  Label as RACLabel,
  Text,
  FieldError,
  type NumberFieldProps as RACNumberFieldProps,
} from 'react-aria-components';
import { clsx } from 'clsx';
import { cn } from '@/shared/utils/cn';
import type { ReactNode } from 'react';
import { surfaceClasses } from '@/config/surface';
import { useControlSize } from './controlSizeContext';

// Types

export interface NumberFieldProps extends Omit<RACNumberFieldProps, 'children'> {
  /** Optional visible label. Omit inside a parameter box and pass `aria-labelledby`. */
  label?: ReactNode;
  /** Unit shown after the value (`s`, `MB`). */
  unit?: string;
  /** Error text; also marks the field invalid. */
  errorMessage?: string;
}

export type StepperProps = Omit<NumberFieldProps, 'unit' | 'formatOptions' | 'step'>;

// Class constants

const groupClasses = clsx(
  surfaceClasses('input'),
  'flex h-9 items-center overflow-clip rounded-lg',
  'focus-within:ring-2 focus-within:ring-[var(--color-focus-ring)]',
  'data-[invalid]:border-danger',
  'data-[disabled]:opacity-50'
);

const inputClasses = clsx(
  'min-w-0 flex-1 bg-transparent px-3 text-sm text-[var(--color-text)] outline-none',
  'tabular-nums'
);

const stepButtonClasses = clsx(
  'flex h-full w-9 shrink-0 items-center justify-center',
  'text-[var(--color-text-secondary)] outline-none',
  'hover:bg-[var(--surface-bg-hover)] hover:text-[var(--color-text)]',
  'data-[focus-visible]:ring-2 data-[focus-visible]:ring-inset data-[focus-visible]:ring-[var(--color-focus-ring)]',
  'data-[disabled]:cursor-not-allowed data-[disabled]:opacity-40'
);

function FieldText({ label, errorMessage }: Pick<NumberFieldProps, 'label' | 'errorMessage'>) {
  return (
    <>
      {label !== undefined && (
        <RACLabel className="mb-1 block text-sm font-medium text-[var(--color-text)]">
          {label}
        </RACLabel>
      )}
      {errorMessage && (
        <FieldError className="mt-1 block text-xs text-[var(--tier-danger-ink)]">
          {errorMessage}
        </FieldError>
      )}
    </>
  );
}

// NumberField

export function NumberField({
  label,
  unit,
  errorMessage,
  className,
  isInvalid,
  ...props
}: NumberFieldProps) {
  const compact = useControlSize() === 'sm';
  return (
    <RACNumberField
      {...props}
      isInvalid={isInvalid ?? Boolean(errorMessage)}
      className={(renderProps) =>
        clsx('flex flex-col', typeof className === 'function' ? className(renderProps) : className)
      }
    >
      <FieldText label={label} />
      <Group className={cn(groupClasses, compact && 'h-8')}>
        <RACInput className={inputClasses} />
        {unit && (
          // `slot="description"` makes RAC wire the unit into the input's
          // aria-describedby, so "300" is announced as "300, s".
          <Text
            slot="description"
            className="shrink-0 pr-3 text-sm text-[var(--color-text-secondary)]"
          >
            {unit}
          </Text>
        )}
      </Group>
      <FieldText errorMessage={errorMessage} />
    </RACNumberField>
  );
}

// Stepper

export function Stepper({ label, errorMessage, className, isInvalid, ...props }: StepperProps) {
  const compact = useControlSize() === 'sm';
  return (
    <RACNumberField
      {...props}
      step={1}
      formatOptions={{ maximumFractionDigits: 0 }}
      isInvalid={isInvalid ?? Boolean(errorMessage)}
      className={(renderProps) =>
        clsx(
          'inline-flex flex-col',
          typeof className === 'function' ? className(renderProps) : className
        )
      }
    >
      <FieldText label={label} />
      <Group className={cn(groupClasses, compact && 'h-8', 'w-32')}>
        <RACButton slot="decrement" className={stepButtonClasses}>
          <span aria-hidden="true">−</span>
        </RACButton>
        <RACInput className={clsx(inputClasses, 'px-0 text-center')} />
        <RACButton slot="increment" className={stepButtonClasses}>
          <span aria-hidden="true">+</span>
        </RACButton>
      </Group>
      <FieldText errorMessage={errorMessage} />
    </RACNumberField>
  );
}
