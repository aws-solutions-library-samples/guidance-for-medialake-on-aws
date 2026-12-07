/**
 * Input, TextArea & TextField — RAC wrappers with theme-aware Tailwind classes.
 *
 * - `Input` renders a styled `<input>`. When used inside a `TextField`, it renders
 *   only the raw `RACInput`. When used standalone, it wraps itself in a `RACTextField`.
 * - `TextArea` renders a styled `<textarea>` (same standalone/nested logic).
 * - `TextField` is a raw RAC TextField wrapper for custom compositions.
 *
 * **Correct composition pattern (login form, etc.):**
 * ```tsx
 * <TextField type="password" value={pw} onChange={setPw}>
 *   <Label>Password</Label>
 *   <Input placeholder="Enter password" />
 * </TextField>
 * ```
 */

import {
  TextField as RACTextField,
  Input as RACInput,
  TextArea as RACTextArea,
  Label as RACLabel,
  InputContext,
  type TextFieldProps as RACTextFieldProps,
  type InputProps as RACInputProps,
} from 'react-aria-components';
import { clsx } from 'clsx';
import React, { useContext } from 'react';
import { surfaceClasses } from '@/config/surface';
import { useControlSize } from './controlSizeContext';

// Types

export interface InputProps extends Omit<RACTextFieldProps, 'type'> {
  /** Optional label displayed above the input. */
  label?: string;
  /** Input size controlling padding and font size. */
  size?: 'sm' | 'md' | 'lg';
  /** Placeholder text for the input element. */
  placeholder?: string;
  /** HTML input type (text, email, password, number, date, etc.) */
  type?: string;
  /** Alias for isDisabled */
  disabled?: boolean;
  /** Max length for the input */
  maxLength?: number;
  /** Input mode hint for virtual keyboards */
  inputMode?: RACInputProps['inputMode'];
  /** Pattern for input validation */
  pattern?: string;
  /** Numeric bounds forwarded to number inputs. */
  min?: number;
  max?: number;
  step?: number;
  /** Key down handler forwarded to the raw input */
  onKeyDown?: React.KeyboardEventHandler<HTMLInputElement>;
  /** Auto-focus the input on mount */
  autoFocus?: boolean;
  /**
   * Classes applied to the `<input>` element itself.
   *
   * `className` styles the field *wrapper* (RAC TextField renders a div around the
   * label and the input), so element-level styling passed there also restyles the
   * LABEL. That is how `font-mono uppercase`, meant to make a country code read
   * `AU`, turned its label into `COUNTRY CODE` in a different typeface from every
   * sibling label in the same form. Same reasoning as `TextAreaProps.textAreaClassName`.
   */
  inputClassName?: string;
}

export interface TextAreaProps extends RACTextFieldProps {
  label?: string;
  size?: 'sm' | 'md' | 'lg';
  placeholder?: string;
  rows?: number;
  disabled?: boolean;
  /**
   * Classes applied to the `<textarea>` element itself. `className` styles the
   * field *wrapper* (RAC TextField renders a div around label and textarea), so
   * element-level styling like `font-mono` passed there only half-applied — the
   * font family inherited into the textarea, anything non-inherited was dropped,
   * and the label got restyled along the way.
   */
  textAreaClassName?: string;
}

export type TextFieldWrapperProps = RACTextFieldProps;

// Class maps

const sizeClasses: Record<NonNullable<InputProps['size']>, string> = {
  sm: 'px-2.5 py-1.5 text-sm',
  md: 'px-3 py-2 text-sm',
  lg: 'px-4 py-2.5 text-base',
};

const labelClasses = clsx('block text-sm font-medium mb-1', 'text-[var(--color-text)]');

const focusRing =
  'focus-visible:ring-2 focus-visible:ring-[var(--color-primary)] focus-visible:ring-offset-2 focus-visible:outline-none';

const inputSurface = surfaceClasses('input');

const baseInputClasses = clsx(
  'w-full',
  'text-[var(--color-text)]',
  'placeholder:text-[var(--color-text-secondary)]',
  'disabled:opacity-50 disabled:cursor-not-allowed',
  'transition-[background-color,border-color,box-shadow,opacity] duration-300'
);

// Shared styled RACInput renderer

interface StyledRACInputProps {
  placeholder?: string;
  type?: string;
  size?: 'sm' | 'md' | 'lg';
  className?: string;
  maxLength?: number;
  inputMode?: RACInputProps['inputMode'];
  pattern?: string;
  min?: number;
  max?: number;
  step?: number;
  onKeyDown?: React.KeyboardEventHandler<HTMLInputElement>;
  autoFocus?: boolean;
  /**
   * Test/aria hooks (`data-*`, `aria-describedby`) that must land on the
   * rendered `<input>` element — not the TextField wrapper div — so
   * `getByTestId(...)` resolves the actual input.
   */
  passthroughAttributes?: Record<string, unknown>;
}

function StyledRACInput({
  placeholder,
  type,
  size: sizeProp,
  className,
  maxLength,
  inputMode,
  pattern,
  min,
  max,
  step,
  onKeyDown,
  autoFocus,
  passthroughAttributes,
}: StyledRACInputProps) {
  const controlSize = useControlSize();
  const size = sizeProp ?? controlSize;
  // Only pass defined props to RACInput so we don't override context values
  // (e.g. type="password" from a parent TextField) with undefined.
  const inputProps: Record<string, unknown> = { ...passthroughAttributes };
  if (placeholder !== undefined) inputProps.placeholder = placeholder;
  if (type !== undefined) inputProps.type = type;
  if (maxLength !== undefined) inputProps.maxLength = maxLength;
  if (inputMode !== undefined) inputProps.inputMode = inputMode;
  if (pattern !== undefined) inputProps.pattern = pattern;
  if (min !== undefined) inputProps.min = min;
  if (max !== undefined) inputProps.max = max;
  if (step !== undefined) inputProps.step = step;
  if (onKeyDown !== undefined) inputProps.onKeyDown = onKeyDown;
  if (autoFocus !== undefined) inputProps.autoFocus = autoFocus;

  return (
    <RACInput
      {...inputProps}
      className={(renderProps) =>
        clsx(
          inputSurface,
          baseInputClasses,
          sizeClasses[size],
          focusRing,
          renderProps.isFocusVisible &&
            'ring-2 ring-[var(--color-primary)] ring-offset-2 outline-none',
          renderProps.isInvalid && 'border-danger focus-within:border-danger',
          className
        )
      }
    />
  );
}

// Input

export function Input({
  label,
  size: sizeProp,
  placeholder,
  type,
  disabled,
  className,
  maxLength,
  inputMode,
  pattern,
  min,
  max,
  step,
  onKeyDown,
  autoFocus,
  inputClassName,
  ...props
}: InputProps) {
  const controlSize = useControlSize();
  const size = sizeProp ?? controlSize;
  // Split test/aria hooks out of the remaining props: `data-*` attributes and
  // `aria-describedby` must land on the rendered <input>, not the RAC
  // TextField wrapper div, or tests silently assert against the wrong node.
  const inputAttributes: Record<string, unknown> = {};
  const fieldProps: Record<string, unknown> = {};
  for (const [key, value] of Object.entries(props)) {
    if (key.startsWith('data-') || key === 'aria-describedby') {
      inputAttributes[key] = value;
    } else {
      fieldProps[key] = value;
    }
  }
  const hasInputAttributes = Object.keys(inputAttributes).length > 0;

  // Detect if we're already inside a TextField (composition pattern).
  // RAC's TextField provides InputContext to its children. If InputContext
  // has content (non-default), we're inside a TextField and should render
  // only the styled RACInput — the parent TextField handles value, onChange,
  // type, name, validation, etc.
  const inputCtx = useContext(InputContext);
  // InputContext default is {} (empty object). When inside a TextField,
  // it contains inputProps like type, name, onChange, etc.
  const isInsideTextField =
    inputCtx !== null && typeof inputCtx === 'object' && Object.keys(inputCtx).length > 0;

  if (isInsideTextField) {
    // Composition child — just the styled <input>
    return (
      <StyledRACInput
        placeholder={placeholder}
        type={type}
        size={size}
        className={clsx(typeof className === 'string' ? className : undefined, inputClassName)}
        maxLength={maxLength}
        inputMode={inputMode}
        pattern={pattern}
        min={min}
        max={max}
        step={step}
        onKeyDown={onKeyDown}
        autoFocus={autoFocus}
        passthroughAttributes={hasInputAttributes ? inputAttributes : undefined}
      />
    );
  }

  // Standalone usage — wrap in RACTextField
  return (
    <RACTextField
      {...(fieldProps as Omit<RACTextFieldProps, 'type'>)}
      type={type}
      isDisabled={disabled ?? (fieldProps.isDisabled as boolean | undefined)}
      className={(renderProps) =>
        clsx('flex flex-col', typeof className === 'function' ? className(renderProps) : className)
      }
    >
      {label && <RACLabel className={labelClasses}>{label}</RACLabel>}
      <StyledRACInput
        placeholder={placeholder}
        type={type}
        size={size}
        className={inputClassName}
        maxLength={maxLength}
        inputMode={inputMode}
        pattern={pattern}
        min={min}
        max={max}
        step={step}
        onKeyDown={onKeyDown}
        autoFocus={autoFocus}
        passthroughAttributes={hasInputAttributes ? inputAttributes : undefined}
      />
    </RACTextField>
  );
}

// TextArea

export function TextArea({
  label,
  size: sizeProp,
  placeholder,
  rows = 3,
  disabled,
  className,
  textAreaClassName,
  ...props
}: TextAreaProps) {
  const controlSize = useControlSize();
  const size = sizeProp ?? controlSize;
  return (
    <RACTextField
      {...props}
      isDisabled={disabled ?? props.isDisabled}
      className={(renderProps) =>
        clsx('flex flex-col', typeof className === 'function' ? className(renderProps) : className)
      }
    >
      {label && <RACLabel className={labelClasses}>{label}</RACLabel>}
      <RACTextArea
        placeholder={placeholder}
        rows={rows}
        className={(renderProps) =>
          clsx(
            inputSurface,
            baseInputClasses,
            sizeClasses[size],
            focusRing,
            'resize-y',
            renderProps.isFocusVisible &&
              'ring-2 ring-[var(--color-primary)] ring-offset-2 outline-none',
            renderProps.isInvalid && 'border-danger focus-within:border-danger',
            textAreaClassName
          )
        }
      />
    </RACTextField>
  );
}

// TextField (raw wrapper for custom compositions)

export function TextField({ className, ...props }: TextFieldWrapperProps) {
  return (
    <RACTextField
      {...props}
      className={(renderProps) =>
        clsx('flex flex-col', typeof className === 'function' ? className(renderProps) : className)
      }
    />
  );
}
