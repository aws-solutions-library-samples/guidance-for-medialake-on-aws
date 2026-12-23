/**
 * SessionListRow — one compact row of a list of sessions (a title, an optional line of
 * detail, an optional trailing marker), selectable.
 *
 * A RAC `Button`, so press, focus ring and keyboard come from React Aria. The selected row
 * carries `aria-current="page"`. Colours come from semantic tokens only, so it follows every
 * theme in light and dark, glass and solid.
 *
 * `variant="tile"` is the same session as a square button for a collapsed list (a rail): the
 * title's first letter, the trailing marker as a badge on its corner, the title as the name.
 *
 * A list that moves focus with the arrow keys (one Tab stop for the whole list) sets
 * `excludeFromTabOrder` on the rows that are not the current stop and handles `onKeyDown` and
 * `onFocus` itself; `data-*` attributes pass through so it can find its rows.
 */

import { type ReactNode, type Ref } from 'react';
import { Button as AriaButton, type ButtonProps as AriaButtonProps } from 'react-aria-components';
import { clsx } from 'clsx';

export interface SessionListRowProps {
  title: string;
  /** A short second line (a time, a count). */
  detail?: ReactNode;
  /** A trailing marker (a status dot, a badge). */
  trailing?: ReactNode;
  selected?: boolean;
  onPress?: () => void;
  className?: string;
  variant?: 'row' | 'tile';
  /** Out of the Tab order (still focusable by script and by click). */
  excludeFromTabOrder?: boolean;
  onKeyDown?: AriaButtonProps['onKeyDown'];
  onFocus?: AriaButtonProps['onFocus'];
  rowRef?: Ref<HTMLButtonElement>;
  [attribute: `data-${string}`]: string | undefined;
}

/** The first letter of a title, for a tile: the first visible character, upper case. */
function monogram(title: string): string {
  const first = [...title.trim()][0];
  return first ? first.toLocaleUpperCase() : '?';
}

export function SessionListRow({
  title,
  detail,
  trailing,
  selected = false,
  onPress,
  className,
  variant = 'row',
  excludeFromTabOrder,
  onKeyDown,
  onFocus,
  rowRef,
  ...rest
}: SessionListRowProps) {
  const dataAttributes = Object.fromEntries(
    Object.entries(rest).filter(([name]) => name.startsWith('data-'))
  );
  if (variant === 'tile') {
    return (
      <AriaButton
        ref={rowRef}
        {...dataAttributes}
        onPress={onPress}
        onKeyDown={onKeyDown}
        onFocus={onFocus}
        excludeFromTabOrder={excludeFromTabOrder}
        aria-label={title}
        aria-current={selected ? 'page' : undefined}
        className={clsx(
          'relative flex h-10 w-10 shrink-0 items-center justify-center rounded-lg',
          'text-sm font-semibold text-[var(--color-text)] outline-none',
          'transition-colors duration-150 motion-reduce:transition-none',
          'hover:bg-[var(--surface-bg)]',
          'focus-visible:ring-2 focus-visible:ring-[var(--color-primary)]',
          selected && 'bg-[var(--color-primary)]/15',
          className
        )}
      >
        <span aria-hidden="true">{monogram(title)}</span>
        {trailing !== undefined && (
          <span className="absolute -right-0.5 -top-0.5 flex">{trailing}</span>
        )}
      </AriaButton>
    );
  }
  return (
    <AriaButton
      ref={rowRef}
      {...dataAttributes}
      onPress={onPress}
      onKeyDown={onKeyDown}
      onFocus={onFocus}
      excludeFromTabOrder={excludeFromTabOrder}
      aria-current={selected ? 'page' : undefined}
      className={clsx(
        'group flex w-full min-w-0 items-center gap-2 rounded-md px-2 py-1.5 text-left',
        'text-sm text-[var(--color-text)] outline-none',
        'transition-colors duration-150 motion-reduce:transition-none',
        'hover:bg-[var(--surface-bg)]',
        'focus-visible:ring-2 focus-visible:ring-[var(--color-primary)]',
        selected && 'bg-[var(--color-primary)]/15 font-semibold',
        className
      )}
    >
      <span className="flex min-w-0 flex-1 flex-col">
        <span className="truncate">{title}</span>
        {detail !== undefined && (
          <span className="truncate text-xs font-normal text-[var(--color-text-secondary)]">
            {detail}
          </span>
        )}
      </span>
      {trailing !== undefined && <span className="shrink-0">{trailing}</span>}
    </AriaButton>
  );
}
