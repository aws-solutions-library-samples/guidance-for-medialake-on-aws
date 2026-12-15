/**
 * ComboBox & ComboBoxItem — RAC wrappers with theme-aware Tailwind classes.
 *
 * An editable select: pick from a list or (with `allowsCustomValue`) type a
 * value that isn't in the list. Styling mirrors `Select`/`Input` (input well
 * trigger + dropdown surface popover) so it's visually consistent.
 */

import {
  ComboBox as RACComboBox,
  Input as RACInput,
  Button as RACButton,
  Label as RACLabel,
  ListBox,
  ListBoxItem,
  Popover,
  type ListBoxItemProps as RACListBoxItemProps,
} from 'react-aria-components';
import { clsx } from 'clsx';
import { cn } from '@/shared/utils/cn';
import type { ReactNode } from 'react';
import { surfaceClasses } from '@/config/surface';
import { useControlSize } from './controlSizeContext';

// Types

export interface ComboBoxProps<T extends object> {
  label?: string;
  items: T[];
  inputValue?: string;
  onInputChange?: (value: string) => void;
  selectedKey?: string | null;
  onSelectionChange?: (key: string | null) => void;
  children: (item: T) => ReactNode;
  allowsCustomValue?: boolean;
  placeholder?: string;
  className?: string;
  isDisabled?: boolean;
  /** Show the list as soon as the field is focused. */
  menuTrigger?: 'focus' | 'input' | 'manual';
  /**
   * Keep the list open while it has no items. Set it when `items` come from a search
   * that answers after the user types: without it the list closes on the keystroke
   * (no items yet) and stays closed when the results arrive.
   */
  allowsEmptyCollection?: boolean;
  /** What the open list says while it has no items (with `allowsEmptyCollection`). */
  emptyLabel?: string;
}

export interface ComboBoxItemProps extends RACListBoxItemProps {
  children: ReactNode;
}

// Class constants (kept in sync with Select)

const fieldClasses = clsx(
  surfaceClasses('input'),
  'flex items-center gap-1',
  'rounded-xl',
  'text-[var(--color-text)]',
  'focus-within:ring-2 focus-within:ring-[var(--color-primary)] focus-within:ring-offset-2'
);

const innerInputClasses = clsx(
  'flex-1 bg-transparent border-0 outline-none',
  'px-3 py-2 text-sm',
  'text-[var(--color-text)] placeholder:text-[var(--color-text-secondary)]'
);

const toggleButtonClasses = clsx(
  'shrink-0 px-2 py-2 text-[var(--color-text-secondary)]',
  'cursor-pointer outline-none'
);

const popoverClasses = clsx(
  surfaceClasses('dropdown'),
  'rounded-xl p-1 min-w-[var(--trigger-width)] z-50',
  'entering:animate-in entering:fade-in entering:zoom-in-95',
  'exiting:animate-out exiting:fade-out exiting:zoom-out-95'
);

const itemClasses = clsx(
  'relative flex items-center gap-2',
  'px-3 py-2 text-sm rounded-lg',
  'cursor-pointer outline-none',
  'text-[var(--color-text)]',
  'transition-colors duration-150'
);

const chevronSvg = (
  <svg
    aria-hidden="true"
    className="h-4 w-4 shrink-0"
    fill="none"
    stroke="currentColor"
    strokeWidth={2}
    viewBox="0 0 24 24"
  >
    <path d="m6 9 6 6 6-6" strokeLinecap="round" strokeLinejoin="round" />
  </svg>
);

// ComboBoxItem

export function ComboBoxItem({ children, ...props }: ComboBoxItemProps) {
  const textValue = props.textValue ?? (typeof children === 'string' ? children : undefined);
  return (
    <ListBoxItem
      {...props}
      textValue={textValue}
      className={(renderProps) =>
        clsx(
          itemClasses,
          renderProps.isHovered && 'bg-[var(--surface-bg-hover)]',
          renderProps.isSelected && 'bg-[var(--color-primary)]/10 font-medium',
          renderProps.isFocusVisible && 'ring-2 ring-[var(--color-primary)] ring-inset outline-none'
        )
      }
    >
      {children}
    </ListBoxItem>
  );
}

// ComboBox

export function ComboBox<T extends object>({
  label,
  items,
  inputValue,
  onInputChange,
  selectedKey,
  onSelectionChange,
  children,
  allowsCustomValue = false,
  placeholder,
  className,
  isDisabled,
  menuTrigger = 'focus',
  allowsEmptyCollection = false,
  emptyLabel,
}: ComboBoxProps<T>) {
  const compact = useControlSize() === 'sm';
  return (
    <RACComboBox
      items={items}
      inputValue={inputValue}
      onInputChange={onInputChange}
      selectedKey={selectedKey}
      onSelectionChange={(key) => onSelectionChange?.(key === null ? null : String(key))}
      allowsCustomValue={allowsCustomValue}
      isDisabled={isDisabled}
      menuTrigger={menuTrigger}
      allowsEmptyCollection={allowsEmptyCollection}
      className={clsx('flex flex-col gap-1', className)}
    >
      {label && (
        <RACLabel className="text-sm font-medium text-[var(--color-text)]">{label}</RACLabel>
      )}
      <div className={fieldClasses}>
        <RACInput
          placeholder={placeholder}
          className={cn(innerInputClasses, compact && 'py-1.5 text-[13px]')}
        />
        <RACButton className={cn(toggleButtonClasses, compact && 'py-1.5')}>{chevronSvg}</RACButton>
      </div>
      <Popover className={popoverClasses}>
        <ListBox
          items={items}
          className="outline-none max-h-60 overflow-auto"
          renderEmptyState={
            emptyLabel
              ? () => <div className="px-3 py-2 text-sm text-text-secondary">{emptyLabel}</div>
              : undefined
          }
        >
          {children}
        </ListBox>
      </Popover>
    </RACComboBox>
  );
}
