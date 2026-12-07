/**
 * ListBox & ListBoxItem — RAC wrappers with theme-aware styling.
 *
 * Wraps RAC's ListBox and ListBoxItem with themed hover/selected states
 * using CSS variables. Keyboard navigation (Arrow keys, Enter to select)
 * is handled by RAC automatically.
 *
 * Focus-visible ring appears only on keyboard navigation (not mouse click),
 * powered by RAC's built-in `isFocusVisible` render prop.
 */

import {
  ListBox as RACListBox,
  ListBoxItem as RACListBoxItem,
  type ListBoxProps as RACListBoxProps,
  type ListBoxItemProps as RACListBoxItemProps,
} from 'react-aria-components';
import { clsx } from 'clsx';

// Types

export type ListBoxProps<T extends object> = RACListBoxProps<T>;

export interface ListBoxItemProps extends RACListBoxItemProps {
  children: React.ReactNode;
}

// Class constants

const listBoxClasses = clsx(
  'outline-none',
  'p-1',
  'rounded-xl',
  'border border-[var(--surface-border)]',
  'bg-[var(--surface-bg)]'
);

const itemBaseClasses = clsx(
  'relative flex items-center gap-2',
  'px-3 py-2 text-sm rounded-lg',
  'cursor-pointer outline-none',
  'text-[var(--color-text)]',
  'transition-colors duration-150'
);

// ListBox

export function ListBox<T extends object>({ className, ...props }: ListBoxProps<T>) {
  return <RACListBox {...props} className={clsx(listBoxClasses, className)} />;
}

// ListBoxItem

export function ListBoxItem({ children, className, ...props }: ListBoxItemProps) {
  return (
    <RACListBoxItem
      {...props}
      className={(renderProps) => {
        const { isHovered, isFocusVisible, isSelected, isDisabled } = renderProps;

        return clsx(
          itemBaseClasses,
          isSelected && 'bg-[var(--color-primary)] text-text-on-primary',
          !isSelected && isHovered && !isDisabled && 'bg-[var(--surface-bg-hover)]',
          isFocusVisible && 'ring-2 ring-[var(--color-primary)] ring-inset outline-none',
          isDisabled && 'opacity-50 cursor-not-allowed',
          typeof className === 'function' ? className(renderProps) : className
        );
      }}
    >
      {children}
    </RACListBoxItem>
  );
}
