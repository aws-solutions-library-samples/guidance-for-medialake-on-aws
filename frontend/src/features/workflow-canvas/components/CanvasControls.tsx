import { memo } from 'react';
import {
  ZoomIn,
  ZoomOut,
  Maximize2,
  Lock,
  Unlock,
  Network,
  Undo2,
  Redo2,
  Rows3,
  Rows4,
} from 'lucide-react';
import { useReactFlow, type FitViewOptions } from '@xyflow/react';
import { useCanvasFitOptions } from '../hooks/useCanvasFitOptions';
import { Tooltip } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { canvasChromeClasses } from '../utils/canvasChrome';
import { useCanvasDensity, useCanvasPreferencesActions } from '../store/canvasPreferencesStore';

export interface CanvasControlsProps {
  /** Whether the canvas is currently locked (non-interactive). */
  isLocked: boolean;
  /** Toggle the canvas locked state. */
  onToggleLock: () => void;
  /**
   * Auto-organize the graph (Dagre layout). Omit to hide the button — e.g.
   * read-only surfaces that never reorganize. Disabled while the canvas is
   * locked or has too few nodes to arrange.
   */
  onAutoOrganize?: () => void;
  /** Disable the Auto-organize button (locked canvas / < 2 nodes). */
  autoOrganizeDisabled?: boolean;
  onUndo?: () => void;
  onRedo?: () => void;
  undoDisabled?: boolean;
  redoDisabled?: boolean;
  /**
   * What the Fit button fits into. Defaults to the editor's insets; a surface
   * with different chrome around the graph (the run view, with its step panel)
   * passes its own, or Fit tucks nodes behind that chrome.
   */
  fitOptions?: FitViewOptions;
  /** Extra class names applied to the outer container (for positioning). */
  className?: string;
  /** Inline style overrides (for positioning). */
  style?: React.CSSProperties;
}

/**
 * Horizontal canvas controls strip — Zoom In / Zoom Out / Fit View / Lock.
 *
 * Intentionally compact (~26px tall) so it reads as a thin toolbar
 * sitting directly on top of the 150px-tall minimap. Uses raw <button>
 * elements instead of the `Button` primitive so we don't inherit the
 * primitive's `sm`-size padding/min-height — keeping the strip tight.
 */
export const CanvasControls = memo(
  ({
    isLocked,
    onToggleLock,
    onAutoOrganize,
    autoOrganizeDisabled = false,
    onUndo,
    onRedo,
    undoDisabled = false,
    redoDisabled = false,
    fitOptions,
    className,
    style,
  }: CanvasControlsProps) => {
    const { t } = useI18n('workflows');
    // Density is a canvas-wide view preference, read here rather than threaded
    // through props: every surface that shows this strip wants the same toggle.
    const density = useCanvasDensity();
    const { toggleDensity } = useCanvasPreferencesActions();
    const compact = density === 'compact';
    const { zoomIn, zoomOut, fitView } = useReactFlow();
    const editorFitOptions = useCanvasFitOptions();
    const fitViewOptions = fitOptions ?? editorFitOptions;

    const iconBtn =
      'w-6 h-6 flex items-center justify-center rounded text-text-secondary ' +
      'hover:bg-[var(--surface-bg-hover)] hover:text-text transition-colors ' +
      'focus-visible:ring-2 focus-visible:ring-[var(--color-primary)] focus-visible:outline-none ' +
      'disabled:opacity-40 disabled:cursor-not-allowed disabled:hover:bg-transparent';

    return (
      <div
        className={canvasChromeClasses({
          padding: 'none',
          rounded: 'lg',
          className: ['flex items-center justify-around px-1 py-0.5', className]
            .filter(Boolean)
            .join(' '),
        })}
        style={style}
        data-onboarding="canvas-controls"
        role="toolbar"
        aria-label={t('CANVAS.ZOOM_IN')}
      >
        <Tooltip content={t('CANVAS.ZOOM_IN')}>
          <button
            type="button"
            onClick={() => zoomIn()}
            aria-label={t('CANVAS.ZOOM_IN')}
            className={iconBtn}
          >
            <ZoomIn className="w-3.5 h-3.5" />
          </button>
        </Tooltip>

        <Tooltip content={t('CANVAS.ZOOM_OUT')}>
          <button
            type="button"
            onClick={() => zoomOut()}
            aria-label={t('CANVAS.ZOOM_OUT')}
            className={iconBtn}
          >
            <ZoomOut className="w-3.5 h-3.5" />
          </button>
        </Tooltip>

        <Tooltip content={t('CANVAS.FIT_VIEW')}>
          <button
            type="button"
            onClick={() => fitView({ ...fitViewOptions, duration: 200 })}
            aria-label={t('CANVAS.FIT_VIEW')}
            className={iconBtn}
          >
            <Maximize2 className="w-3.5 h-3.5" />
          </button>
        </Tooltip>

        {onUndo && (
          <Tooltip content={t('CANVAS.UNDO_SHORTCUT')}>
            <button
              type="button"
              onClick={onUndo}
              disabled={undoDisabled}
              aria-label={t('CANVAS.UNDO')}
              className={iconBtn}
            >
              <Undo2 className="w-3.5 h-3.5" />
            </button>
          </Tooltip>
        )}

        {onRedo && (
          <Tooltip content={t('CANVAS.REDO_SHORTCUT')}>
            <button
              type="button"
              onClick={onRedo}
              disabled={redoDisabled}
              aria-label={t('CANVAS.REDO')}
              className={iconBtn}
            >
              <Redo2 className="w-3.5 h-3.5" />
            </button>
          </Tooltip>
        )}

        {onAutoOrganize && (
          <Tooltip content={t('CANVAS.AUTO_ORGANIZE')}>
            <button
              type="button"
              onClick={() => {
                onAutoOrganize();
                // Re-frame the freshly arranged graph. Deferred a frame so the
                // new positions are committed before React Flow measures.
                requestAnimationFrame(() => fitView({ ...fitViewOptions, duration: 300 }));
              }}
              disabled={autoOrganizeDisabled}
              aria-label={t('CANVAS.AUTO_ORGANIZE')}
              className={iconBtn}
            >
              <Network className="w-3.5 h-3.5" />
            </button>
          </Tooltip>
        )}

        <Tooltip content={compact ? t('CANVAS.DENSITY_COMFORTABLE') : t('CANVAS.DENSITY_COMPACT')}>
          <button
            type="button"
            onClick={toggleDensity}
            aria-label={compact ? t('CANVAS.DENSITY_COMFORTABLE') : t('CANVAS.DENSITY_COMPACT')}
            aria-pressed={compact}
            className={iconBtn}
          >
            {compact ? <Rows4 className="w-3.5 h-3.5" /> : <Rows3 className="w-3.5 h-3.5" />}
          </button>
        </Tooltip>

        <Tooltip content={isLocked ? t('CANVAS.UNLOCK_VIEW') : t('CANVAS.LOCK_VIEW')}>
          <button
            type="button"
            onClick={onToggleLock}
            aria-label={isLocked ? t('CANVAS.UNLOCK_VIEW') : t('CANVAS.LOCK_VIEW')}
            className={iconBtn}
          >
            {isLocked ? <Lock className="w-3.5 h-3.5" /> : <Unlock className="w-3.5 h-3.5" />}
          </button>
        </Tooltip>
      </div>
    );
  }
);

CanvasControls.displayName = 'CanvasControls';

export default CanvasControls;
