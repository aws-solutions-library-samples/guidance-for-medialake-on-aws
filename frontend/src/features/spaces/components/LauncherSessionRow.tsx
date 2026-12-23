/**
 * One recent Agents chat on the launcher: the Agents icon in its colour, the title, a second
 * line, and a short time at the right. Built here (not from `SessionListRow`) because that row is
 * shared with the Agents Space and has no icon or time slot.
 */
import type { CSSProperties, ReactNode } from 'react';
import { Button as AriaButton } from 'react-aria-components';
import type { TileAccent } from '@/shared/components/ui/primitives';

export interface LauncherSessionRowProps {
  title: string;
  detail: string;
  time: string;
  accent: TileAccent;
  icon: ReactNode;
  onPress: () => void;
}

export function LauncherSessionRow({
  title,
  detail,
  time,
  accent,
  icon,
  onPress,
}: LauncherSessionRowProps) {
  return (
    <AriaButton
      onPress={onPress}
      style={{ '--tile-color': `var(--tile-${accent}, var(--tile-slate))` } as CSSProperties}
      className={[
        'flex w-full min-w-0 items-center gap-3 rounded-lg px-2 py-1.5 text-left outline-none',
        'transition-colors duration-150 hover:bg-[var(--surface-bg)]',
        'focus-visible:ring-2 focus-visible:ring-[var(--color-primary)]',
      ].join(' ')}
    >
      <span
        aria-hidden="true"
        className="flex h-6 w-6 shrink-0 items-center justify-center rounded-md bg-[var(--tile-color)] text-white [&>svg]:h-3 [&>svg]:w-3"
      >
        {icon}
      </span>
      <span className="flex min-w-0 flex-1 flex-col">
        <span className="truncate text-[13px] font-semibold text-[var(--color-text)]">{title}</span>
        <span className="truncate text-xs text-[var(--color-text-secondary)]">{detail}</span>
      </span>
      <span className="shrink-0 text-xs text-[var(--color-text-secondary)]">{time}</span>
    </AriaButton>
  );
}
