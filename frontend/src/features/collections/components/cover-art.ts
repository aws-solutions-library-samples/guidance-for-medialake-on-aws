/**
 * Cover-art constants, separate from the component so fast refresh keeps working
 * (a module exporting both a component and a value cannot be hot-replaced).
 */

/** A small, deliberately fixed palette — arbitrary colour pickers age badly. */
export const COVER_COLORS = [
  '#64748b',
  '#0ea5e9',
  '#6366f1',
  '#a855f7',
  '#ec4899',
  '#ef4444',
  '#f97316',
  '#eab308',
  '#22c55e',
  '#14b8a6',
] as const;
