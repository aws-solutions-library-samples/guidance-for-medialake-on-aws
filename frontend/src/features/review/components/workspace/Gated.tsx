/**
 * Gated — explains why a group of controls is disabled for this caller.
 *
 * A disabled button takes no hover or focus, so the reason cannot hang off the button
 * itself. One focusable wrapper per GROUP of controls carries the tooltip and the
 * accessible name: keyboard users get one extra stop per group, not one per button.
 * Renders its children unchanged when there is no reason.
 */

import type { ReactNode } from 'react';
import { clsx } from 'clsx';
import { Focusable, Tooltip } from '@/shared/components/ui/primitives';

export function Gated({
  reason,
  children,
  className,
}: {
  reason: string | null;
  children: ReactNode;
  className?: string;
}) {
  if (!reason) return <>{children}</>;
  return (
    <Tooltip content={reason}>
      <Focusable>
        <span
          role="group"
          tabIndex={0}
          aria-label={reason}
          className={clsx(
            'inline-flex rounded-xl focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-primary)]',
            className
          )}
        >
          {children}
        </span>
      </Focusable>
    </Tooltip>
  );
}
