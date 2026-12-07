/**
 * PanelToggleButton Component
 *
 * A button to collapse/expand metadata panels.
 * Uses Lucide icons consistently with the rest of the application.
 *
 * @requirements 17.6
 */

import { clsx } from 'clsx';
import { ChevronLeft, ChevronRight } from 'lucide-react';

export interface PanelToggleButtonProps {
  /** Panel position - determines icon direction */
  position: 'left' | 'right';
  /** Whether the panel is currently open */
  isOpen: boolean;
  /** Callback when button is clicked */
  onToggle: () => void;
  /** Optional className for additional styling */
  className?: string;
}

export function PanelToggleButton({
  position,
  isOpen,
  onToggle,
  className,
}: PanelToggleButtonProps) {
  const isLeft = position === 'left';

  // Determine which icon to show based on position and state
  // Left panel: open = ChevronLeft (collapse), closed = ChevronRight (expand)
  // Right panel: open = ChevronRight (collapse), closed = ChevronLeft (expand)
  const showLeftIcon = isLeft ? isOpen : !isOpen;
  const Icon = showLeftIcon ? ChevronLeft : ChevronRight;

  const label = isOpen ? `Collapse ${position} panel` : `Expand ${position} panel`;

  return (
    <button
      type="button"
      onClick={onToggle}
      aria-label={label}
      aria-expanded={isOpen}
      className={clsx(
        // Base styles
        'absolute top-1/2 -translate-y-1/2 z-40',
        // Position based on panel side
        isLeft ? '-right-3' : '-left-3',
        // Size and shape
        'w-6 h-12 rounded-full',
        // Surface styling
        'surface-backdrop',
        'bg-[var(--surface-bg)] border border-[var(--surface-border)] hover:bg-surface',
        // Icon color
        'text-text-secondary hover:text-text',
        // Transitions (GPU-accelerated)
        'transition-all duration-200',
        'hover:scale-110',
        // Focus styles (keyboard only)
        'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary focus-visible:ring-offset-2',
        // Flex for centering icon
        'flex items-center justify-center',
        className
      )}
    >
      <Icon className="w-4 h-4" aria-hidden="true" />
    </button>
  );
}
