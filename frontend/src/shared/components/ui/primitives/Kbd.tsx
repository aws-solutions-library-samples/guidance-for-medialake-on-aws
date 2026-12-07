/**
 * Kbd — semantic `<kbd>` element for keyboard shortcut display.
 *
 * Uses surface background and border from CSS variables with monospace font.
 */

import { type HTMLAttributes } from 'react';
import { cn } from '@/shared/utils/cn';

// Types

export interface KbdProps extends HTMLAttributes<HTMLElement> {
  /** Key combination parts rendered individually (e.g. ['⌘', 'K']) */
  keys?: string[];
}

// Kbd

export function Kbd({ keys, className, children, ...props }: KbdProps) {
  // `cn` (tailwind-merge) so a caller's colour, e.g. `text-current` inside a filled
  // button, replaces the default rather than losing to it on CSS order.
  const baseClasses = cn(
    'inline-flex items-center gap-0.5',
    'px-1.5 py-0.5 text-xs font-mono rounded-md',
    'bg-[var(--surface-bg)] border border-[var(--surface-border)]',
    'text-[var(--color-text-secondary)]',
    'shadow-sm',
    className
  );

  if (keys && keys.length > 0) {
    return (
      <span className="inline-flex items-center gap-1">
        {keys.map((key, i) => (
          <kbd key={i} className={baseClasses} {...props}>
            {key}
          </kbd>
        ))}
      </span>
    );
  }

  return (
    <kbd className={baseClasses} {...props}>
      {children}
    </kbd>
  );
}
