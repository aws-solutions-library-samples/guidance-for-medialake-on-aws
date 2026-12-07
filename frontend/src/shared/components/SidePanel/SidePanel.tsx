/**
 * SidePanel — Unified collapsible/expandable side panel component.
 *
 * Supports inline, absolute, and fixed positioning modes with optional
 * portal rendering, resize handles, and glassmorphism surface styling.
 */

import { memo, useCallback, type KeyboardEvent, type ReactNode } from 'react';
import { createPortal } from 'react-dom';
import { motion, AnimatePresence } from 'framer-motion';
import { ChevronLeft, ChevronRight } from 'lucide-react';
import clsx from 'clsx';
import { useResizable } from '@/hooks/useResizable';
import { useI18n } from '@/i18n';

// Types

export type SidePanelPosition = 'inline' | 'absolute' | 'fixed';
export type SidePanelSide = 'left' | 'right';

export interface SidePanelProps {
  /** Whether the panel is expanded or collapsed */
  isOpen: boolean;
  /** Toggle callback */
  onToggle: () => void;
  /** Current width in pixels (only used when open) */
  width?: number;
  /** Width change callback for resize */
  onWidthChange?: (width: number) => void;
  /** Minimum width in pixels */
  minWidth?: number;
  /** Maximum width in pixels */
  maxWidth?: number;
  /** Default width if width prop not provided */
  defaultWidth?: number;
  /** Positioning mode */
  position?: SidePanelPosition;
  /** Which side the panel is on */
  side?: SidePanelSide;
  /** Whether the panel can be resized by dragging */
  resizable?: boolean;
  /** Fill the containing row without overwriting the persisted desktop width. */
  fillWidth?: boolean;
  /** Whether to render via portal (for fixed position) */
  portal?: boolean;
  /** Panel content when expanded */
  children: ReactNode;
  /** Optional header content */
  header?: ReactNode;
  /** Accessibility label */
  ariaLabel?: string;
  /** Additional CSS classes */
  className?: string;
  /** Collapsed rail width in pixels */
  collapsedWidth?: number;
  /** Whether to use elevated surface styling */
  elevated?: boolean;
  /** Fixed position offset from left (for fixed/portal positioning) */
  leftOffset?: number;
  /** Fixed position offset from top (for fixed positioning) */
  topOffset?: string;
  /** Height override (for fixed positioning) */
  height?: string;
  /** Absolute position insets (for absolute positioning) */
  insets?: { top?: string; bottom?: string; left?: string; right?: string };
  /** Accessible label for the expand control. Defaults to a generic "Expand panel". */
  expandLabel?: string;
  /** Accessible label for the collapse control. Defaults to a generic "Collapse panel". */
  collapseLabel?: string;
  /** Short visible label identifying what the collapsed rail reopens. */
  collapsedLabel?: string;
}

// Constants

const DEFAULT_WIDTH = 320;
const DEFAULT_COLLAPSED_WIDTH = 32;
const DEFAULT_MIN_WIDTH = 200;
const DEFAULT_MAX_WIDTH = 600;

// Animation variants (GPU-only: transform + opacity)

const panelVariants = {
  left: {
    hidden: { opacity: 0, x: -16 },
    visible: { opacity: 1, x: 0 },
    exit: { opacity: 0, x: -16 },
  },
  right: {
    hidden: { opacity: 0, x: 16 },
    visible: { opacity: 1, x: 0 },
    exit: { opacity: 0, x: 16 },
  },
};

const transition = { duration: 0.2, ease: [0.25, 0.46, 0.45, 0.94] as const };

// Helpers

/** Build position styles for the container. */
function getPositionStyles(
  position: SidePanelPosition,
  side: SidePanelSide,
  leftOffset?: number,
  topOffset?: string,
  height?: string,
  insets?: SidePanelProps['insets']
): React.CSSProperties | undefined {
  if (position === 'inline') return { height: '100%' };

  if (position === 'absolute') {
    const defaults =
      side === 'left'
        ? { top: '1rem', bottom: '1rem', left: '1rem' }
        : { top: '1rem', bottom: '1rem', right: '1rem' };
    return {
      position: 'absolute',
      top: insets?.top ?? defaults.top,
      bottom: insets?.bottom ?? defaults.bottom,
      left: insets?.left ?? (side === 'left' ? defaults.left : undefined),
      right: insets?.right ?? (side === 'right' ? defaults.right : undefined),
    };
  }

  // fixed
  return {
    position: 'fixed',
    top: topOffset ?? '0',
    left: side === 'left' ? (leftOffset != null ? `${leftOffset}px` : '0') : undefined,
    right: side === 'right' ? '0' : undefined,
    height: height ?? '100vh',
    zIndex: 40,
  };
}

// Sub-components

interface CollapsedRailProps {
  side: SidePanelSide;
  collapsedWidth: number;
  onToggle: () => void;
  ariaLabel: string;
  expandLabel: string;
  collapsedLabel?: string;
  positionStyles?: React.CSSProperties;
  className?: string;
}

const CollapsedRail = memo(function CollapsedRail({
  side,
  collapsedWidth,
  onToggle,
  ariaLabel,
  expandLabel,
  collapsedLabel,
  positionStyles,
  className,
}: CollapsedRailProps) {
  const ChevronIcon = side === 'left' ? ChevronRight : ChevronLeft;

  const handleKeyDown = useCallback(
    (e: KeyboardEvent<HTMLDivElement>) => {
      if (e.key === 'Enter' || e.key === ' ') {
        e.preventDefault();
        onToggle();
      }
    },
    [onToggle]
  );

  return (
    <div
      role="complementary"
      aria-label={ariaLabel}
      tabIndex={0}
      onClick={onToggle}
      onKeyDown={handleKeyDown}
      className={clsx(
        'flex flex-col items-center justify-center gap-2 rounded-xl cursor-pointer',
        'surface-elevated-backdrop surface-noise',
        'bg-[var(--surface-bg)] border border-[var(--surface-border)]',
        'hover:bg-[var(--surface-bg-hover)] transition-colors duration-200',
        className
      )}
      style={{
        width: collapsedWidth,
        ...positionStyles,
      }}
    >
      <ChevronIcon className="w-4 h-4 text-text-secondary" aria-hidden="true" />
      {collapsedLabel && (
        <span
          className="text-[10px] font-semibold uppercase tracking-wide text-text-secondary [writing-mode:vertical-rl] rotate-180"
          aria-hidden="true"
        >
          {collapsedLabel}
        </span>
      )}
      <span className="sr-only">{expandLabel}</span>
    </div>
  );
});

interface ToggleButtonProps {
  side: SidePanelSide;
  isOpen: boolean;
  onToggle: () => void;
  collapseLabel: string;
}

const ToggleButton = memo(function ToggleButton({
  side,
  isOpen,
  onToggle,
  collapseLabel,
}: ToggleButtonProps) {
  const ChevronIcon = side === 'left' ? ChevronLeft : ChevronRight;
  const positionClass = side === 'left' ? '-right-3' : '-left-3';

  return (
    <button
      type="button"
      onClick={onToggle}
      aria-expanded={isOpen}
      aria-label={collapseLabel}
      className={clsx(
        'absolute top-1/2 -translate-y-1/2',
        positionClass,
        'w-6 h-16 rounded-lg z-20 pointer-events-auto',
        'surface-backdrop surface-noise',
        'bg-[var(--surface-bg)] border border-[var(--surface-border)]',
        'shadow-lg',
        'hover:bg-[var(--surface-bg-hover)]',
        'flex items-center justify-center',
        'cursor-pointer transition-colors duration-200'
      )}
    >
      <ChevronIcon className="w-4 h-4 text-text-secondary" aria-hidden="true" />
    </button>
  );
});

// Main component

export const SidePanel = memo(function SidePanel({
  isOpen,
  onToggle,
  width: controlledWidth,
  onWidthChange,
  minWidth = DEFAULT_MIN_WIDTH,
  maxWidth = DEFAULT_MAX_WIDTH,
  defaultWidth = DEFAULT_WIDTH,
  position = 'inline',
  side = 'left',
  resizable = false,
  fillWidth = false,
  portal = false,
  children,
  header,
  ariaLabel,
  className,
  collapsedWidth = DEFAULT_COLLAPSED_WIDTH,
  elevated = false,
  leftOffset,
  topOffset,
  height,
  insets,
  expandLabel: expandLabelProp,
  collapseLabel: collapseLabelProp,
  collapsedLabel,
}: SidePanelProps) {
  const { t } = useI18n('common');

  // Resize hook
  const {
    width: internalWidth,
    isResizing,
    resizeHandleProps,
  } = useResizable({
    initialWidth: controlledWidth ?? defaultWidth,
    minWidth,
    maxWidth,
    onWidthChange,
    side,
  });

  const activeWidth = controlledWidth ?? internalWidth;

  // Position styles
  const positionStyles = getPositionStyles(position, side, leftOffset, topOffset, height, insets);

  // Labels
  const label = ariaLabel ?? t('ACCESSIBILITY.SIDE_PANEL');
  const expandLabel = expandLabelProp ?? t('ACCESSIBILITY.EXPAND_PANEL');
  const collapseLabel = collapseLabelProp ?? t('ACCESSIBILITY.COLLAPSE_PANEL');

  // Animation variants based on side
  const variants = panelVariants[side];

  // Render

  const content = (
    <AnimatePresence mode="wait" initial={false}>
      {!isOpen ? (
        <motion.div
          key="collapsed"
          variants={variants}
          initial="hidden"
          animate="visible"
          exit="exit"
          transition={transition}
          className={position === 'inline' ? 'h-full' : undefined}
          style={{ display: 'flex' }}
        >
          <CollapsedRail
            side={side}
            collapsedWidth={collapsedWidth}
            onToggle={onToggle}
            ariaLabel={label}
            expandLabel={expandLabel}
            collapsedLabel={collapsedLabel}
            positionStyles={positionStyles}
            className={className}
          />
        </motion.div>
      ) : (
        <motion.aside
          key="expanded"
          role="complementary"
          aria-label={label}
          variants={variants}
          initial="hidden"
          animate="visible"
          exit="exit"
          transition={transition}
          className={clsx('relative', className)}
          style={{
            overflow: 'visible',
            width: fillWidth ? '100%' : activeWidth,
            ...positionStyles,
          }}
        >
          {/* Inner content wrapper — clips content, holds visual styles */}
          <div
            className={clsx(
              'flex flex-col h-full overflow-hidden rounded-xl',
              elevated
                ? 'surface-elevated-backdrop surface-noise'
                : 'surface-backdrop surface-noise',
              'bg-[var(--surface-bg)] border border-[var(--surface-border)]',
              'shadow-[0_8px_32px_var(--surface-shadow)]'
            )}
          >
            {/* Header */}
            {header && (
              <div className="shrink-0 border-b border-[var(--surface-border)]">{header}</div>
            )}

            {/* Content */}
            <div className="flex-1 overflow-y-auto scrollbar-thin" data-panel-scroll-container>
              {children}
            </div>
          </div>

          {/* Toggle button — outside overflow-hidden so it can protrude */}
          <ToggleButton
            side={side}
            isOpen={isOpen}
            onToggle={onToggle}
            collapseLabel={collapseLabel}
          />

          {/* Resize handles — split into top and bottom to avoid the center collapse button */}
          {resizable && (
            <>
              <div
                onMouseDown={resizeHandleProps.onMouseDown}
                role="separator"
                aria-orientation="vertical"
                aria-label={t('ACCESSIBILITY.RESIZE_SIDEBAR')}
                className={clsx(
                  'absolute w-1.5 z-30 cursor-col-resize group/resize',
                  'opacity-0 hover:opacity-100 transition-opacity duration-200',
                  'bg-[var(--surface-border)] rounded-full',
                  isResizing && 'opacity-100 bg-gradient-to-b from-primary/60 to-accent/60',
                  side === 'left' ? 'right-0' : 'left-0'
                )}
                style={{ top: '10%', height: '20%' }}
              />
              <div
                onMouseDown={resizeHandleProps.onMouseDown}
                role="separator"
                aria-orientation="vertical"
                aria-label={t('ACCESSIBILITY.RESIZE_SIDEBAR')}
                className={clsx(
                  'absolute w-1.5 z-30 cursor-col-resize group/resize',
                  'opacity-0 hover:opacity-100 transition-opacity duration-200',
                  'bg-[var(--surface-border)] rounded-full',
                  isResizing && 'opacity-100 bg-gradient-to-b from-primary/60 to-accent/60',
                  side === 'left' ? 'right-0' : 'left-0'
                )}
                style={{ bottom: '10%', height: '20%' }}
              />
            </>
          )}
        </motion.aside>
      )}
    </AnimatePresence>
  );

  if (portal) {
    return createPortal(content, document.body);
  }

  return content;
});
