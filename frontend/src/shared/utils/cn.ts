/**
 * cn — class composition with Tailwind conflict resolution.
 *
 * Combines `clsx` (conditional class assembly) with `tailwind-merge`
 * (last-one-wins resolution of conflicting Tailwind utilities). Use this in
 * primitives that accept a `className` override so a caller's `p-0` actually
 * replaces the size map's `px-3 py-1.5` instead of losing to stylesheet order.
 */

import { clsx, type ClassValue } from 'clsx';
import { twMerge } from 'tailwind-merge';

export function cn(...inputs: ClassValue[]): string {
  return twMerge(clsx(inputs));
}
