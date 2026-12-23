import { X } from 'lucide-react';
import { clsx } from 'clsx';
import { useKeyboard } from '@/hooks/useKeyboard';
import { useResizable } from '@/hooks/useResizable';
import { ReactNode, useRef } from 'react';
import { createPortal } from 'react-dom';
import { useI18n } from '@/i18n';
import { usePanelFocus } from './usePanelFocus';

export interface SlidePanelProps {
  /** Whether the panel is open */
  isOpen: boolean;
  /** Callback when panel should close */
  onClose: () => void;
  /** Panel title */
  title: string;
  /** Optional subtitle */
  subtitle?: string;
  /** Panel content */
  children: ReactNode;
  /** Optional header actions (buttons, etc.) */
  headerActions?: ReactNode;
  /**
   * Optional custom header content. When provided it REPLACES the default
   * title/subtitle block (the close button + headerActions still render to its
   * right), letting a consumer render a compact single-line header. Falls back
   * to title/subtitle when omitted so existing panels are unchanged.
   */
  headerContent?: ReactNode;
  /** Optional class override for the header container (e.g. tighter padding). */
  headerClassName?: string;
  /**
   * Optional class override for the close (X) button. When provided it REPLACES
   * the default boxed styling — pass a bare style to render just the icon.
   */
  closeButtonClassName?: string;
  /** Optional footer content */
  footer?: ReactNode;
  /** Initial width in pixels */
  initialWidth?: number;
  /** Minimum width in pixels */
  minWidth?: number;
  /** Maximum width in pixels */
  maxWidth?: number;
  /** Whether the panel is resizable */
  resizable?: boolean;
  /**
   * When true, the panel's height fits its content (capped to the viewport)
   * instead of always spanning the full available height. Use for panels whose
   * content is short and shouldn't leave a large empty vertical gap (e.g. the
   * notification center when empty or with a few items). Defaults to false so
   * existing full-height panels are unchanged.
   */
  fitContent?: boolean;
  /** Reports width changes from the resize handle (layout space reservation). */
  onWidthChange?: (width: number) => void;
  /** Additional class names for the panel */
  className?: string;
  /** Z-index for the panel */
  zIndex?: number;
  /** ARIA label for accessibility */
  ariaLabel?: string;
  /**
   * Close when keyboard focus moves outside the panel. Set it for a panel drawn
   * OVER the page (the notification center), so Tab never reaches content the panel
   * covers. Leave it off for panels used alongside the page (chat, asset bin).
   */
  closeOnFocusOut?: boolean;
  /**
   * Landmark role. `dialog` (default) for panels drawn over the page; `complementary`
   * for a panel read alongside it, such as an entity's Activity.
   */
  role?: 'dialog' | 'complementary';
  /**
   * Where Escape is heard. `document` (default) closes on any Escape; `panel` only on one
   * pressed inside the panel and not already handled by an inner control.
   */
  escapeScope?: 'document' | 'panel';
}

/**
 * SlidePanel - A reusable slide-in panel component with surface styling.
 *
 * This serves as the base component for panels like ChatPanel, AssetBinPanel, etc.
 * It provides consistent styling, animations, resize functionality, and accessibility.
 *
 * @example
 * ```tsx
 * <SlidePanel
 *   isOpen={isOpen}
 *   onClose={handleClose}
 *   title="My Panel"
 *   subtitle="Optional description"
 *   headerActions={<Button>Action</Button>}
 *   footer={<div>Footer content</div>}
 * >
 *   <div>Panel content here</div>
 * </SlidePanel>
 * ```
 */
export function SlidePanel({
  isOpen,
  onClose,
  title,
  subtitle,
  children,
  headerActions,
  headerContent,
  headerClassName,
  closeButtonClassName,
  footer,
  initialWidth = 380,
  minWidth = 320,
  maxWidth = 600,
  resizable = true,
  onWidthChange,
  className,
  zIndex = 40,
  ariaLabel,
  fitContent = false,
  closeOnFocusOut = false,
  role = 'dialog',
  escapeScope = 'document',
}: SlidePanelProps) {
  const { t } = useI18n(['common']);
  const panelRef = useRef<HTMLElement>(null);
  usePanelFocus(panelRef, { isOpen, onClose, closeOnFocusOut });
  const { width, isResizing, resizeHandleProps } = useResizable({
    initialWidth,
    minWidth,
    maxWidth,
    onWidthChange,
    side: 'right',
  });

  useKeyboard({
    onEscape: onClose,
    enabled: isOpen && escapeScope === 'document',
  });

  if (!isOpen) {
    return null;
  }

  // Anchored to the viewport, so it must not be laid out inside whatever subtree
  // opened it. `position: fixed` resolves against the nearest ancestor that
  // establishes a containing block, and `backdrop-filter` establishes one — which
  // every `surface-elevated-backdrop` surface in this app sets. Rendered in place
  // inside such a surface, the panel took the surface's origin instead of the
  // viewport's while still sizing itself with `100vh`: opening the metadata
  // version history from the asset detail's right rail put the panel at y=161
  // instead of y=80 and ran it 71px past the bottom of a 900px viewport, where the
  // rail's `overflow: hidden` clipped the oldest versions and their promote /
  // rollback buttons out of reach. Portalling to `document.body` keeps the top offset
  // and the viewport height meaning what they say, for every consumer. Same
  // reason the sibling `SidePanel` portals.
  return createPortal(
    <aside
      ref={panelRef}
      // Programmatic focus target on open (see usePanelFocus); not a Tab stop.
      tabIndex={-1}
      className={clsx(
        // Keyboard-only ring, so a keyboard user sees where focus landed on open;
        // a pointer open shows nothing.
        'focus:outline-none focus-visible:ring-2 focus-visible:ring-primary',
        // Base positioning and sizing
        // Below the shell bar and the tenant banner (`--shell-top`, 48px with the bar alone), 2rem lower.
        'fixed top-[calc(var(--shell-top,48px)+2rem)] right-[10px]',
        // Height: full available height by default; fit-to-content (capped to
        // the viewport) when requested so short content doesn't leave a big gap.
        fitContent
          ? 'max-h-[calc(100vh-var(--shell-top,48px)-42px)]'
          : 'h-[calc(100vh-var(--shell-top,48px)-42px)]',
        // Glass morphism styling
        'surface-elevated-backdrop surface-noise border rounded-2xl',
        'shadow-[0_8px_32px_rgba(0,0,0,0.2),0_0_80px_color-mix(in_srgb,var(--color-primary)_5%,transparent)]',
        // Layout
        'flex flex-col overflow-hidden',
        // Animation
        'animate-slide-in-right',
        // Semantic tokens
        'bg-[var(--panel-background)] border-[var(--panel-border)]',
        className
      )}
      style={{
        // Clamp to the viewport: a right-hand drawer wider than the screen gets
        // positioned partly off-screen to the left, which clips its own header and
        // composer labels. Observed at 390px, where a 420px panel sat at left:-40px.
        //
        // The 20px allows for the panel's own `right-[10px]` inset plus a matching
        // gap on the left. Clamping to plain 100vw is not enough — it still left the
        // panel 10px off-screen because the right inset pushes it further left.
        width: `min(${width}px, calc(100vw - 20px))`,
        zIndex,
      }}
      // Non-modal: the page stays usable and focus is not trapped, so the panel
      // must not claim `aria-modal` — that told assistive tech the rest of the
      // page was inert while Tab walked straight into it.
      role={role}
      aria-label={ariaLabel || title}
      // Panel-scoped Escape: only a key pressed inside the panel closes it, and one an
      // inner control (a menu, a select, a tooltip) already handled does not.
      onKeyDown={
        escapeScope === 'panel'
          ? (event) => {
              if (event.key === 'Escape' && !event.defaultPrevented) {
                event.stopPropagation();
                onClose();
              }
            }
          : undefined
      }
    >
      {/* Resize Handle */}
      {resizable && (
        <div
          {...resizeHandleProps}
          className={clsx(
            resizeHandleProps.className,
            'group/resize',
            isResizing && 'bg-gradient-to-b from-primary/60 to-accent/60'
          )}
        >
          <div
            className={clsx(
              'absolute top-1/2 left-1/2 w-1 h-8 -translate-x-1/2 -translate-y-1/2 rounded-full transition-all duration-200',
              'bg-[var(--surface-border)] group-hover/resize:bg-[var(--surface-border-hover)]'
            )}
          />
        </div>
      )}

      {/* Header */}
      <div
        className={clsx(
          'p-4 border-b flex items-center justify-between shrink-0',
          'border-[var(--panel-header-border)] bg-[var(--panel-header-background)]',
          headerClassName
        )}
      >
        {headerContent ? (
          <div className="flex-1 min-w-0">{headerContent}</div>
        ) : (
          <div className="flex-1 min-w-0">
            <h3 className={clsx('text-lg font-semibold truncate', 'text-text')}>{title}</h3>
            {subtitle && (
              <p className={clsx('text-xs mt-0.5 truncate', 'text-text-secondary')}>{subtitle}</p>
            )}
          </div>
        )}

        <div className="flex items-center gap-2 shrink-0 ml-3">
          {headerActions}
          <button
            onClick={onClose}
            className={
              closeButtonClassName ??
              clsx(
                'w-7 h-7 flex items-center justify-center border rounded-lg cursor-pointer transition-all duration-300 hover:scale-105',
                // Raised tier — a second translucent surface-bg inside the
                // glass panel double-tinted.
                'bg-[var(--surface-raised-bg)] border-[var(--surface-raised-border)]',
                'hover:bg-[var(--surface-bg-hover)]'
              )
            }
            aria-label={t('ACCESSIBILITY.CLOSE_PANEL')}
          >
            <X
              className={clsx(
                'w-4 h-4 stroke-[2.5]',
                // When a consumer supplies a custom button style (e.g. a bare
                // hover-glow), let the icon inherit that color; otherwise use the
                // default secondary tint.
                closeButtonClassName ? 'text-current' : 'text-text-secondary'
              )}
            />
          </button>
        </div>
      </div>

      {/* Content */}
      <div className="flex-1 overflow-y-auto scrollbar-thin">{children}</div>

      {/* Footer */}
      {footer && (
        <div
          className={clsx(
            'p-4 border-t shrink-0',
            'border-[var(--panel-header-border)] bg-[var(--panel-header-background)]'
          )}
        >
          {footer}
        </div>
      )}
    </aside>,
    document.body
  );
}
