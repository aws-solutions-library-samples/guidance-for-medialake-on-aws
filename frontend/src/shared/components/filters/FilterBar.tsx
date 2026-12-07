/**
 * FilterBar / FilterField — the standard labelled filter row.
 *
 * One row of controls, each captioned above itself, the free-text field growing and
 * the bounded ones at fixed widths. That shape already existed on the pipelines list
 * (`Search` / `Status` / `Tag`) but was open-coded there as `flex items-center gap-3`
 * with `flex-1` and `w-48` wrappers, so every other list page re-decided it and drifted
 * — some captioned their controls, some relied on placeholders, some put the label
 * inside the control.
 *
 * `FilterField` renders the caption as a decorative `<span>`, not a `<label>`. Two
 * reasons: the controls in this row are a mix of inputs and popover BUTTONS, and a
 * `<label for>` pointing at a button is not a thing; and each control already carries
 * its own accessible name (`aria-label` on inputs, an axis-plus-count name on
 * `FilterTrigger`). Rendering a real label as well would announce the axis twice.
 *
 * Widths are a config, not a per-page decision, so a `Status` control is the same
 * width on every page that has one.
 */

import { clsx } from 'clsx';
import type { ReactNode } from 'react';

/**
 * `grow` takes the remaining space (with a floor, so it never collapses next to
 * several fixed fields); the rest are fixed so bounded controls line up across pages.
 */
export type FilterFieldWidth = 'grow' | 'sm' | 'md' | 'lg';

const WIDTH_CLASSES: Record<FilterFieldWidth, string> = {
  grow: 'min-w-56 flex-1',
  sm: 'w-40',
  md: 'w-48',
  lg: 'w-64',
};

export interface FilterBarProps {
  children: ReactNode;
  className?: string;
}

export function FilterBar({ children, className }: FilterBarProps) {
  return (
    // `items-end` rather than `items-center`: fields align on their CONTROLS even when
    // one of them has no caption or wraps to a second line. Centring made an uncaptioned
    // control float half a line high, which is what the old per-child `pb-1` hacks were
    // compensating for.
    <div className={clsx('flex flex-wrap items-end gap-3', className)}>{children}</div>
  );
}

export interface FilterFieldProps {
  /** Caption shown above the control. Decorative — see the module note. */
  label: string;
  width?: FilterFieldWidth;
  children: ReactNode;
  className?: string;
}

export function FilterField({ label, width = 'md', children, className }: FilterFieldProps) {
  return (
    <div className={clsx(WIDTH_CLASSES[width], className)}>
      <span aria-hidden="true" className="mb-1 block text-sm font-medium text-[var(--color-text)]">
        {label}
      </span>
      {children}
    </div>
  );
}
