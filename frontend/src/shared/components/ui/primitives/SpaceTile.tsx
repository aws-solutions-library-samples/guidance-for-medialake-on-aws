/**
 * SpaceTile — a launcher tile: the Space's icon on a chip in its tile colour, its name and its
 * short line. A RAC `Button`, so press, focus ring and keyboard come from React Aria.
 *
 * Vertical: a 72px rounded square, then the name and the short line, centred. The square is one
 * hue, a soft top-to-bottom gradient from the Space's `--tile-<name>` token (set once for light and
 * once for dark in `index.css`) to a darker mix of it made with `color-mix`; no new token. The top
 * is the token itself, not lightened: white on the amber token is only 3.2 to 1. Text comes from
 * semantic tokens, so the tile follows every theme in light and dark, glass and solid. An
 * unknown accent falls back to slate. Hover lift only when the user has not asked for reduced
 * motion.
 *
 * Built so a locked state can be added later (a `locked` prop that dims the chip and swaps the
 * action); phase 1 shows only Spaces the user can open.
 */

import type { CSSProperties, ReactNode } from 'react';
import { Button as AriaButton } from 'react-aria-components';
import { clsx } from 'clsx';

export const TILE_ACCENTS = [
  'teal',
  'amber',
  'violet',
  'rose',
  'coral',
  'blue',
  'green',
  'slate',
] as const;
export type TileAccent = (typeof TILE_ACCENTS)[number];

export interface SpaceTileProps {
  name: string;
  /** The short line under the name. */
  tagline?: string;
  accent: TileAccent;
  /** The Space's icon, drawn white on the colour chip. */
  icon: ReactNode;
  onPress?: () => void;
  className?: string;
}

export function SpaceTile({ name, tagline, accent, icon, onPress, className }: SpaceTileProps) {
  return (
    <AriaButton
      onPress={onPress}
      data-accent={accent}
      style={{ '--tile-color': `var(--tile-${accent}, var(--tile-slate))` } as CSSProperties}
      className={clsx(
        'group flex w-full min-w-0 flex-col items-center gap-2 rounded-2xl p-2 text-center outline-none',
        'transition-colors duration-150 motion-safe:transition-[transform,background-color]',
        'hover:bg-[var(--surface-bg)] motion-safe:hover:-translate-y-0.5',
        'focus-visible:ring-2 focus-visible:ring-[var(--tile-color)]',
        className
      )}
    >
      <span
        aria-hidden="true"
        className={clsx(
          'flex h-[72px] w-[72px] shrink-0 items-center justify-center rounded-[18px] text-white',
          'bg-[linear-gradient(to_bottom,var(--tile-color),color-mix(in_srgb,var(--tile-color)_78%,black))]',
          'shadow-[inset_0_1px_0_rgba(255,255,255,0.3),0_6px_14px_-6px_rgba(0,0,0,0.5)]',
          '[&>svg]:h-7 [&>svg]:w-7'
        )}
      >
        {icon}
      </span>
      <span className="flex w-full min-w-0 flex-col gap-0.5">
        <span className="line-clamp-2 text-[13px] font-semibold leading-tight text-[var(--color-text)]">
          {name}
        </span>
        {tagline && (
          <span className="line-clamp-2 text-xs leading-tight text-[var(--color-text-secondary)]">
            {tagline}
          </span>
        )}
      </span>
    </AriaButton>
  );
}
