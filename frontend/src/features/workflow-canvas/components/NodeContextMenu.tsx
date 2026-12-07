/**
 * NodeContextMenu — right-click menu for a canvas node.
 *
 * Point-anchored (the shared `Menu` is trigger-anchored, which a right-click
 * has no trigger for), styled with the same surface and item classes so it
 * reads as the app's menu. Every action delegates to `useCanvasCommands`, so
 * the menu, the hotkeys and the toolbar cannot disagree about what "duplicate"
 * does. Closes on pick, Escape, outside press, or scroll.
 */

import { useEffect, useMemo, useRef } from 'react';
import { clsx } from 'clsx';
import { Copy, CopyPlus, Hash, Settings, Trash2, Boxes, Ungroup } from 'lucide-react';
import { useI18n } from '@/i18n';
import { surfaceClasses } from '@/config/surface';

export interface NodeContextMenuState {
  instanceId: string;
  x: number;
  y: number;
  /** Set when the node belongs to a block (or IS a collapsed block's proxy). */
  blockInstanceId?: string;
  /** The menu was opened on a collapsed block: only block actions apply. */
  isBlockProxy?: boolean;
}

export interface NodeContextMenuProps {
  state: NodeContextMenuState;
  onOpenSettings: (id: string) => void;
  onDuplicate: (id: string) => void;
  onCopy: (id: string) => void;
  onCopyInstanceId: (id: string) => void;
  onDelete: (id: string) => void;
  /** Save the selection (or this node plus the selection) as a reusable block. */
  onSaveAsBlock?: (id: string) => void;
  /** Delete every member of the block this node belongs to. */
  onDeleteBlock?: (blockInstanceId: string) => void;
  /** Keep the members, drop the grouping. */
  onUngroupBlock?: (blockInstanceId: string) => void;
  onClose: () => void;
  /** Editing disabled (canvas lock): duplicate/delete are hidden. */
  readOnly?: boolean;
}

const itemClasses = clsx(
  'relative flex w-full items-center gap-2 rounded-lg px-3 py-2 text-left text-sm',
  'cursor-pointer outline-none text-[var(--color-text)] transition-colors duration-150',
  'hover:bg-[var(--surface-bg-hover)] focus-visible:bg-[var(--surface-bg-hover)]'
);

export function NodeContextMenu({
  state,
  onOpenSettings,
  onDuplicate,
  onCopy,
  onCopyInstanceId,
  onDelete,
  onSaveAsBlock,
  onDeleteBlock,
  onUngroupBlock,
  onClose,
  readOnly = false,
}: NodeContextMenuProps) {
  const { t } = useI18n('workflows');
  const ref = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const onDown = (e: PointerEvent) => {
      if (ref.current && !ref.current.contains(e.target as Node)) onClose();
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onClose();
    };
    window.addEventListener('pointerdown', onDown, true);
    window.addEventListener('keydown', onKey);
    window.addEventListener('wheel', onClose, { passive: true });
    ref.current?.querySelector<HTMLButtonElement>('button')?.focus();
    return () => {
      window.removeEventListener('pointerdown', onDown, true);
      window.removeEventListener('keydown', onKey);
      window.removeEventListener('wheel', onClose);
    };
  }, [onClose]);

  const style = useMemo(() => {
    const w = 208;
    const h = readOnly ? 120 : state.blockInstanceId ? 300 : 220;
    return {
      left: Math.max(8, Math.min(state.x, window.innerWidth - w - 8)),
      top: Math.max(8, Math.min(state.y, window.innerHeight - h - 8)),
      width: w,
    };
  }, [state.x, state.y, readOnly]);

  const pick = (fn: (id: string) => void) => () => {
    fn(state.instanceId);
    onClose();
  };

  const block = state.blockInstanceId;
  const pickBlock = (fn?: (id: string) => void) => () => {
    if (fn && block) fn(block);
    onClose();
  };
  const blockItems =
    !readOnly && block ? (
      <>
        {onUngroupBlock && (
          <button
            type="button"
            role="menuitem"
            className={itemClasses}
            onClick={pickBlock(onUngroupBlock)}
          >
            <Ungroup className="h-4 w-4 text-text-secondary" />
            {t('BLOCKS.UNGROUP_MENU')}
          </button>
        )}
        {onDeleteBlock && (
          <button
            type="button"
            role="menuitem"
            className={clsx(itemClasses, '!text-danger')}
            onClick={pickBlock(onDeleteBlock)}
          >
            <Trash2 className="h-4 w-4" />
            {t('BLOCKS.DELETE_BLOCK_MENU')}
          </button>
        )}
      </>
    ) : null;

  // On a collapsed block the node-level items would target the proxy, which is
  // not a node — so the menu offers the block's own actions and nothing else.
  if (state.isBlockProxy) {
    return (
      <div
        ref={ref}
        role="menu"
        aria-label={t('BLOCKS.SECTION')}
        className={clsx(surfaceClasses('dropdown'), 'fixed z-50 rounded-xl p-1 shadow-xl')}
        style={style}
      >
        {blockItems}
      </div>
    );
  }

  return (
    <div
      ref={ref}
      role="menu"
      aria-label={t('NODE_PANEL.TITLE')}
      className={clsx(surfaceClasses('dropdown'), 'fixed z-50 rounded-xl p-1 shadow-xl')}
      style={style}
    >
      <button type="button" role="menuitem" className={itemClasses} onClick={pick(onOpenSettings)}>
        <Settings className="h-4 w-4 text-text-secondary" />
        {t('CANVAS.OPEN_SETTINGS')}
        <kbd className="ml-auto font-mono text-[10px] text-text-tertiary">{'↵'}</kbd>
      </button>
      {!readOnly && (
        <button type="button" role="menuitem" className={itemClasses} onClick={pick(onDuplicate)}>
          <CopyPlus className="h-4 w-4 text-text-secondary" />
          {t('CANVAS.DUPLICATE')}
          <kbd className="ml-auto font-mono text-[10px] text-text-tertiary">
            {'⌘D' /* i18n-exempt: key glyph */}
          </kbd>
        </button>
      )}
      {!readOnly && onSaveAsBlock && (
        <button type="button" role="menuitem" className={itemClasses} onClick={pick(onSaveAsBlock)}>
          <Boxes className="h-4 w-4 text-text-secondary" />
          {t('BLOCKS.SAVE_AS_BLOCK')}
        </button>
      )}
      <button type="button" role="menuitem" className={itemClasses} onClick={pick(onCopy)}>
        <Copy className="h-4 w-4 text-text-secondary" />
        {t('CANVAS.COPY')}
        <kbd className="ml-auto font-mono text-[10px] text-text-tertiary">{'⌘C'}</kbd>
      </button>
      <button
        type="button"
        role="menuitem"
        className={itemClasses}
        onClick={pick(onCopyInstanceId)}
      >
        <Hash className="h-4 w-4 text-text-secondary" />
        {t('CANVAS.COPY_INSTANCE_ID')}
      </button>
      {!readOnly && (
        <>
          <div className="mx-2 my-1 border-t border-[var(--surface-border)]" />
          <button
            type="button"
            role="menuitem"
            className={clsx(itemClasses, '!text-danger')}
            onClick={pick(onDelete)}
          >
            <Trash2 className="h-4 w-4" />
            {t('CANVAS.DELETE_NODE')}
            <kbd className="ml-auto font-mono text-[10px] text-text-tertiary">{'⌫'}</kbd>
          </button>
        </>
      )}
      {blockItems && (
        <>
          <div className="mx-2 my-1 border-t border-[var(--surface-border)]" />
          {blockItems}
        </>
      )}
    </div>
  );
}
