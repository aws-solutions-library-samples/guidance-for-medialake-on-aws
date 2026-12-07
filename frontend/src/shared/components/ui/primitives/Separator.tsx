/**
 * Separator — semantic `<hr>` element with surface border color.
 *
 * Supports horizontal (default) and vertical orientations.
 */

import { type HTMLAttributes } from 'react';
import { clsx } from 'clsx';

// Types

export interface SeparatorProps extends HTMLAttributes<HTMLHRElement> {
  /** Orientation of the separator */
  orientation?: 'horizontal' | 'vertical';
}

// Separator

export function Separator({ orientation = 'horizontal', className, ...props }: SeparatorProps) {
  return (
    <hr
      role="separator"
      aria-orientation={orientation}
      className={clsx(
        'border-[var(--surface-border)] shrink-0',
        orientation === 'horizontal' ? 'border-t w-full h-0' : 'border-l h-full w-0 inline-block',
        className
      )}
      {...props}
    />
  );
}
