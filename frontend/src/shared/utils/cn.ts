/**
 * cn — class composition with Tailwind conflict resolution.
 *
 * Combines `clsx` (conditional class assembly) with `tailwind-merge`
 * (last-one-wins resolution of conflicting Tailwind utilities). Use this in
 * primitives that accept a `className` override so a caller's `p-0` actually
 * replaces the size map's `px-3 py-1.5` instead of losing to stylesheet order.
 *
 * tailwind-merge only knows the default theme. It reads an unknown `text-*` as a
 * COLOUR, so the micro type scale from `tailwind.config.ts` (`text-micro-1`…`3`)
 * was dropped whenever a text colour followed it: `text-micro-1 text-text` merged
 * to `text-text`, and the element fell back to its inherited size. Registering the
 * three tiers as font sizes keeps the size and the colour side by side.
 */

import { clsx, type ClassValue } from 'clsx';
import { extendTailwindMerge } from 'tailwind-merge';

/** The custom font sizes in `tailwind.config.ts` (`theme.extend.fontSize`). */
const MICRO_TEXT_SIZES = ['micro-1', 'micro-2', 'micro-3'];

const twMerge = extendTailwindMerge({
  extend: {
    theme: {
      text: MICRO_TEXT_SIZES,
    },
  },
});

export function cn(...inputs: ClassValue[]): string {
  return twMerge(clsx(inputs));
}
