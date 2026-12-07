/**
 * @deprecated Use SidePanel from '@/shared/components/SidePanel' instead.
 * This component will be removed after full migration.
 *
 * ResizablePanel Component
 *
 * A collapsible, resizable panel for the asset detail page.
 * Supports left and right positioning with surface-token styling.
 * When collapsed, shows a thin rail with toggle button on the screen edge.
 *
 * @requirements 17.1, 17.2, Panel 2.1, Panel 2.2, Panel 2.3, 16.1, 16.2
 */

import { useRef, useEffect, useCallback } from 'react';
import { clsx } from 'clsx';
import { ChevronLeft, ChevronRight } from 'lucide-react';
import { useResizable } from '@/hooks/useResizable';
import { PANEL_MIN_WIDTH, PANEL_MAX_WIDTH } from '../../store/assetDetailStore';

/** Width of the collapsed rail in pixels */
const COLLAPSED_RAIL_WIDTH = 32;

export interface ResizablePanelProps {
  /** Panel position - left or right side of the layout */
  position: 'left' | 'right';
  /** Whether the panel is currently open */
  isOpen: boolean;
  /** Current panel width in pixels */
  width: number;
  /** Callback when panel open state changes */
  onToggle: () => void;
  /** Callback when panel width changes */
  onWidthChange: (width: number) => void;
  /** Panel content */
  children: React.ReactNode;
  /** Optional ARIA label for accessibility */
  ariaLabel?: string;
  /** Optional className for additional styling */
  className?: string;
}

export function ResizablePanel({
  position,
  isOpen,
  width,
  onToggle,
  onWidthChange,
  children,
  ariaLabel,
  className,
}: ResizablePanelProps) {
  const panelRef = useRef<HTMLDivElement>(null);
  const previousWidthRef = useRef<number>(width);

  // Store previous width when collapsing
  useEffect(() => {
    if (isOpen) {
      previousWidthRef.current = width;
    }
  }, [isOpen, width]);

  // Use the existing useResizable hook
  const { resizeHandleProps, isResizing } = useResizable({
    initialWidth: width,
    minWidth: PANEL_MIN_WIDTH,
    maxWidth: PANEL_MAX_WIDTH,
    onWidthChange,
    side: position,
  });

  // Handle keyboard navigation
  const handleKeyDown = useCallback(
    (event: React.KeyboardEvent) => {
      if (event.key === 'Escape' && isOpen) {
        onToggle();
      }
    },
    [isOpen, onToggle]
  );

  const isLeft = position === 'left';

  // Determine which icon to show based on position and state
  // Left panel: open = ChevronLeft (collapse), closed = ChevronRight (expand)
  // Right panel: open = ChevronRight (collapse), closed = ChevronLeft (expand)
  const showLeftIcon = isLeft ? isOpen : !isOpen;
  const ToggleIcon = showLeftIcon ? ChevronLeft : ChevronRight;
  const toggleLabel = isOpen ? `Collapse ${position} panel` : `Expand ${position} panel`;

  // When collapsed, show a thin rail with toggle button
  if (!isOpen) {
    return (
      <div
        ref={panelRef}
        role="region"
        aria-label={ariaLabel || `${position} metadata panel`}
        aria-expanded={false}
        className={clsx(
          'relative flex flex-col h-full items-center justify-center',
          'rounded-xl',
          'transition-all duration-300 ease-out',
          'surface-elevated-backdrop surface-noise',
          'bg-[var(--panel-background)] border border-[var(--panel-border)]',
          'cursor-pointer',
          'hover:bg-surface',
          className
        )}
        style={{ width: `${COLLAPSED_RAIL_WIDTH}px` }}
        onClick={onToggle}
        onKeyDown={(e) => {
          if (e.key === 'Enter' || e.key === ' ') {
            e.preventDefault();
            onToggle();
          }
        }}
        tabIndex={0}
      >
        <button
          type="button"
          onClick={(e) => {
            e.stopPropagation();
            onToggle();
          }}
          aria-label={toggleLabel}
          aria-expanded={false}
          className={clsx(
            'p-2 rounded-lg',
            'text-text-secondary hover:text-text hover:bg-surface',
            'transition-colors duration-150',
            'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary'
          )}
        >
          <ToggleIcon className="w-4 h-4" aria-hidden="true" />
        </button>
      </div>
    );
  }

  // Expanded panel
  return (
    <div
      ref={panelRef}
      role="region"
      aria-label={ariaLabel || `${position} metadata panel`}
      aria-expanded={true}
      onKeyDown={handleKeyDown}
      className={clsx(
        'relative flex flex-col h-full',
        'rounded-xl',
        'transition-all duration-300 ease-out',
        'surface-elevated-backdrop surface-noise',
        'bg-[var(--panel-background)] border border-[var(--panel-border)] shadow-lg',
        className
      )}
      style={{
        width: `${width}px`,
        minWidth: `${PANEL_MIN_WIDTH}px`,
        maxWidth: `${PANEL_MAX_WIDTH}px`,
      }}
    >
      {/* Panel content */}
      <div className="flex-1 overflow-y-auto overflow-x-hidden">{children}</div>

      {/* Toggle button - vertically centered, 50% in / 50% out of panel */}
      <button
        type="button"
        onClick={onToggle}
        aria-label={toggleLabel}
        aria-expanded={true}
        className={clsx(
          'absolute top-1/2 -translate-y-1/2 z-20',
          // Position 50% outside the panel
          isLeft ? '-right-3' : '-left-3',
          // Square shape with rounded edges
          'w-7 h-7 flex items-center justify-center rounded-md',
          // Background and border for visibility
          'surface-backdrop surface-noise',
          'bg-surface border border-border',
          'text-text-secondary hover:text-text hover:bg-[var(--surface-bg-hover)]',
          'shadow-lg',
          'transition-all duration-150',
          'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary'
        )}
      >
        <ToggleIcon className="w-4 h-4" aria-hidden="true" />
      </button>

      {/* Resize handle */}
      <div
        {...resizeHandleProps}
        className={clsx(
          resizeHandleProps.className,
          isLeft ? 'right-0' : 'left-0',
          // Theme accent gradient — hardcoded blue/purple ignored the palette.
          'hover:bg-gradient-to-b hover:from-primary/30 hover:to-secondary/30',
          isResizing && 'bg-gradient-to-b from-primary/60 to-secondary/60'
        )}
        aria-label={`Resize ${position} panel`}
        role="separator"
        aria-orientation="vertical"
        aria-valuenow={width}
        aria-valuemin={PANEL_MIN_WIDTH}
        aria-valuemax={PANEL_MAX_WIDTH}
      />
    </div>
  );
}
