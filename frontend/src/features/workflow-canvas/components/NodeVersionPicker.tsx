/**
 * NodeVersionPicker — popover that lets users drag a specific version
 * of a node from the palette onto the canvas.
 *
 * Fetches versions lazily via `useNodeVersions(nodeId)` — gated by `isOpen`
 * so palettes with many nodes don't fan out requests.
 *
 * Each row is draggable and emits the same payload shape consumed by
 * `WorkflowCanvas.onDrop`:
 *     { nodeId, version, title, category }
 *
 * Click does nothing — dragging is the only interaction.
 */

import { memo, useCallback, useEffect, useRef } from 'react';
import { createPortal } from 'react-dom';
import { AlertTriangle } from 'lucide-react';
import { useI18n } from '@/i18n';
import { Chip, Spinner } from '@/shared/components/ui/primitives';
import { useNodeVersions } from '../api/nodeHooks';
import type { NodeSummary, VersionSummary } from '../api/nodeTypes';
import { logger } from '@/utils/logger';

// Types

interface NodeVersionPickerProps {
  node: NodeSummary;
  isOpen: boolean;
  onClose: () => void;
  /** Anchor rect used to position the popover next to the trigger. */
  anchorRect: DOMRect | null;
}

// Component

export const NodeVersionPicker = memo(
  ({ node, isOpen, onClose, anchorRect }: NodeVersionPickerProps) => {
    const { t } = useI18n('workflows');
    const popoverRef = useRef<HTMLDivElement>(null);

    // Lazy fetch — only when open
    const { data: versions, isLoading, isError } = useNodeVersions(isOpen ? node.nodeId : '');

    // Close on outside click / Escape
    useEffect(() => {
      if (!isOpen) return;

      const handleClick = (event: MouseEvent) => {
        if (popoverRef.current && !popoverRef.current.contains(event.target as Node)) {
          onClose();
        }
      };
      const handleKey = (event: KeyboardEvent) => {
        if (event.key === 'Escape') onClose();
      };

      document.addEventListener('mousedown', handleClick);
      document.addEventListener('keydown', handleKey);
      return () => {
        document.removeEventListener('mousedown', handleClick);
        document.removeEventListener('keydown', handleKey);
      };
    }, [isOpen, onClose]);

    const onDragStart = useCallback(
      (event: React.DragEvent, version: string) => {
        event.dataTransfer.setData(
          'application/reactflow',
          JSON.stringify({
            nodeId: node.nodeId,
            version,
            title: node.title,
            category: node.category,
          })
        );
        event.dataTransfer.effectAllowed = 'move';
        logger.debug('[NodeVersionPicker] Drag started', {
          nodeId: node.nodeId,
          version,
        });
        onClose();
      },
      [node, onClose]
    );

    if (!isOpen || !anchorRect) return null;

    // Drop the popover *below* the trigger and right-align it to the trigger's
    // right edge so it stays on-screen even when the palette is docked against
    // the right edge of the viewport. Rendered through a portal (below) so it
    // escapes the palette's `overflow-hidden` + `backdrop-filter` ancestor,
    // which would otherwise clip it and break `position: fixed`.
    const PANEL_WIDTH = 256; // matches w-64
    const viewportPad = 8;
    const style: React.CSSProperties = {
      position: 'fixed',
      top: anchorRect.bottom + 4,
      left: Math.max(viewportPad, anchorRect.right - PANEL_WIDTH),
      zIndex: 50,
    };

    return createPortal(
      <div
        ref={popoverRef}
        role="dialog"
        aria-label={t('CANVAS.NODE_VERSION_PICKER', { title: node.title })}
        style={style}
        className="w-64 rounded-lg border border-[var(--surface-border)] bg-[var(--surface-elevated-bg)] shadow-lg surface-elevated-backdrop"
      >
        <div className="px-3 py-2 border-b border-[var(--surface-border)]">
          <p className="text-xs font-medium text-text">
            {t('CANVAS.NODE_VERSION_PICKER', { title: node.title })}
          </p>
          <p className="text-[10px] text-text-secondary mt-0.5">
            {t('CANVAS.NODE_VERSION_DRAG_HINT')}
          </p>
        </div>

        <div className="max-h-64 overflow-y-auto p-1">
          {isLoading && (
            <div className="flex items-center justify-center py-6">
              <Spinner size="sm" label={t('CANVAS.NODE_VERSION_LOADING')} />
            </div>
          )}

          {isError && !isLoading && (
            <div className="flex items-center gap-2 px-2 py-3 text-danger text-xs">
              <AlertTriangle className="w-3.5 h-3.5 flex-shrink-0" />
              <span>{t('CANVAS.NODE_VERSION_LOAD_FAILED')}</span>
            </div>
          )}

          {!isLoading &&
            !isError &&
            versions?.map((version) => (
              <VersionRow
                key={version.version}
                version={version}
                isLatest={version.version === node.latestVersion}
                onDragStart={(e) => onDragStart(e, version.version)}
              />
            ))}

          {!isLoading && !isError && versions?.length === 0 && (
            <div className="px-2 py-3 text-text-secondary text-xs">
              {t('CANVAS.NODE_VERSION_LOAD_FAILED')}
            </div>
          )}
        </div>
      </div>,
      document.body
    );
  }
);

NodeVersionPicker.displayName = 'NodeVersionPicker';

// VersionRow

interface VersionRowProps {
  version: VersionSummary;
  isLatest: boolean;
  onDragStart: (event: React.DragEvent) => void;
}

const VersionRow = memo(({ version, isLatest, onDragStart }: VersionRowProps) => {
  const { t } = useI18n('workflows');

  const ariaParts = [version.version];
  if (isLatest) ariaParts.push(t('CANVAS.NODE_VERSION_LATEST_LABEL'));

  return (
    <div
      draggable
      onDragStart={onDragStart}
      role="option"
      aria-label={ariaParts.join(', ')}
      className="
        flex items-center justify-between gap-2 px-2 py-1.5 rounded-md
        cursor-grab active:cursor-grabbing
        hover:bg-[var(--surface-bg-hover)] transition-colors
      "
    >
      <span className="text-xs font-medium text-text truncate">{version.version}</span>
      <div className="flex items-center gap-1 flex-shrink-0">
        {isLatest && (
          <Chip variant="primary" size="sm">
            {t('CANVAS.NODE_VERSION_LATEST_LABEL')}
          </Chip>
        )}
      </div>
    </div>
  );
});

VersionRow.displayName = 'VersionRow';

export default NodeVersionPicker;
