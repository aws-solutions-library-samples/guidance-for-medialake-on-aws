/**
 * Label — Lightweight styled `<label>` element.
 *
 * A semantic label with theme-aware Tailwind classes. Used standalone (workflow canvas
 * fields, connector forms) with `htmlFor`, and as the visible label of a RAC `TextField`
 * composition (`<TextField><Label/><Input/></TextField>`).
 *
 * Rendered through RAC's `Label` so that, inside a field, it picks up the field's label
 * wiring (`id` + `for`). A bare `<label>` there left the input with no accessible name,
 * and the browser fell back to the placeholder (WCAG 1.3.1, 2.5.3). Outside a RAC field
 * there is no label context and it is a plain `<label>`.
 */

import { clsx } from 'clsx';
import type { LabelHTMLAttributes, ReactNode } from 'react';
import { Label as RACLabel } from 'react-aria-components';

// Types

export interface LabelProps extends LabelHTMLAttributes<HTMLLabelElement> {
  children: ReactNode;
}

// Label

export function Label({ children, className, ...props }: LabelProps) {
  return (
    <RACLabel
      {...props}
      className={clsx('block text-sm font-medium', 'text-[var(--color-text)]', className)}
    >
      {children}
    </RACLabel>
  );
}
