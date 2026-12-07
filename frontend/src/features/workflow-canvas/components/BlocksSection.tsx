/**
 * BlocksSection — the palette's saved subgraphs.
 *
 * Sits above the node categories: a block is the larger unit, and the person
 * who has one for "transcode" should find it before the three nodes it is made
 * of. Drag carries `application/medialake-block` (distinct from the node MIME
 * type so the canvas's drop handler can tell the two apart), and the hover card
 * reads the block's derived Needs / Gives, in the same words a node's card uses.
 *
 * Tenant blocks can be deleted here; system blocks cannot, and say so.
 */

import { memo, useCallback, useState } from 'react';
import { Boxes, ChevronDown, ChevronRight, Pencil, Trash2 } from 'lucide-react';
import { clsx } from 'clsx';
import { Tooltip } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { localizeBlock } from '../utils/localizedManifestText';
import { useApiError } from '@/shared/api';
import { DynamicIcon } from '@/shared/utils/iconMap';
import { useBlocks, useDeleteBlock, type Block, type BlockPort } from '../api/blockHooks';
import { KIND_COLORS, primaryKind, toPort } from '../config/handleKinds';
import type { PaletteDensity } from '../store/palettePreferencesStore';
import { EditBlockDialog } from './EditBlockDialog';

export const BLOCK_DRAG_TYPE = 'application/medialake-block';

export interface BlocksSectionProps {
  density: PaletteDensity;
  /** Palette search, so blocks filter with the same box the nodes do. */
  searchQuery?: string;
}

function matches(block: Block, q: string): boolean {
  if (!q) return true;
  const needle = q.toLowerCase();
  return (
    block.name.toLowerCase().includes(needle) ||
    block.description.toLowerCase().includes(needle) ||
    block.tags.some((t) => t.toLowerCase().includes(needle)) ||
    block.members.some((m) => m.nodeType.includes(needle))
  );
}

export const BlocksSection = memo(({ density, searchQuery = '' }: BlocksSectionProps) => {
  const { t, currentLanguage } = useI18n('workflows');
  const { data: blocks, isLoading } = useBlocks();
  const [expanded, setExpanded] = useState(true);

  // Search matches the English and the reader's language alike.
  const visible = (blocks ?? []).filter(
    (b) => matches(b, searchQuery) || matches(localizeBlock(b, currentLanguage), searchQuery)
  );
  // Nothing saved yet and not searching: say so once, quietly, rather than
  // rendering an empty header the user has to wonder about.
  if (!isLoading && (blocks ?? []).length === 0 && !searchQuery) {
    return (
      <div className="px-3 py-2 text-xs text-text-tertiary">
        <span className="flex items-center gap-2 font-medium text-text-secondary">
          <Boxes className="h-3.5 w-3.5" />
          {t('BLOCKS.SECTION')}
        </span>
        <p className="mt-0.5 leading-snug">{t('BLOCKS.EMPTY')}</p>
      </div>
    );
  }
  if (visible.length === 0) return null;

  return (
    <div className="rounded-lg overflow-hidden">
      <button
        type="button"
        onClick={() => setExpanded((v) => !v)}
        className="w-full flex items-center gap-2 px-3 py-2 hover:bg-[var(--surface-bg-hover)] transition-colors rounded-lg"
        aria-expanded={expanded}
        aria-label={t('BLOCKS.SECTION')}
      >
        <Boxes className="w-4 h-4 text-text-secondary" />
        <span className="flex-1 text-left text-sm font-medium text-text">
          {t('BLOCKS.SECTION')}
        </span>
        <span className="text-xs text-text-secondary">{visible.length}</span>
        {expanded ? (
          <ChevronDown className="w-4 h-4 text-text-secondary" />
        ) : (
          <ChevronRight className="w-4 h-4 text-text-secondary" />
        )}
      </button>
      {expanded && (
        <div
          className={clsx(
            'pl-2 pr-1 pb-1',
            density === 'grid' ? 'grid grid-cols-2 gap-1' : 'space-y-0.5'
          )}
        >
          {visible.map((block) => (
            <BlockItem key={block.blockId} block={block} density={density} />
          ))}
        </div>
      )}
    </div>
  );
});
BlocksSection.displayName = 'BlocksSection';

// ---------------------------------------------------------------------------

const BlockItem = memo(({ block, density }: { block: Block; density: PaletteDensity }) => {
  const { t, currentLanguage } = useI18n('workflows');
  // What the item draws; dragging and editing use `block` itself.
  const shown = localizeBlock(block, currentLanguage);
  const { handleError } = useApiError();
  const remove = useDeleteBlock();
  const [editing, setEditing] = useState(false);

  const onDragStart = useCallback(
    (event: React.DragEvent) => {
      event.dataTransfer.setData(BLOCK_DRAG_TYPE, JSON.stringify({ blockId: block.blockId }));
      event.dataTransfer.effectAllowed = 'move';
    },
    [block.blockId]
  );

  const onDelete = useCallback(
    async (event: React.MouseEvent) => {
      event.stopPropagation();
      event.preventDefault();
      try {
        await remove.mutateAsync(block.blockId);
      } catch (error) {
        handleError(error);
      }
    },
    [block.blockId, remove, handleError]
  );

  return (
    <>
      {editing && <EditBlockDialog block={block} onClose={() => setEditing(false)} />}
      <Tooltip delay={500} placement="left" content={<BlockHoverCard block={shown} />}>
        <div
          draggable
          onDragStart={onDragStart}
          tabIndex={0}
          data-block-id={block.blockId}
          className={clsx(
            'group flex items-center gap-2 rounded-lg px-2 py-1.5 transition-colors',
            'cursor-grab hover:bg-[var(--surface-bg-hover)] active:cursor-grabbing',
            'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-primary)]',
            density === 'grid' && 'min-w-0'
          )}
        >
          <div className="w-6 h-6 rounded-md flex items-center justify-center flex-shrink-0 bg-[var(--color-secondary)]/15">
            <DynamicIcon
              icon={block.icon || 'boxes'}
              className="w-3.5 h-3.5 text-[var(--color-secondary)]"
            />
          </div>
          <div className="min-w-0 flex-1">
            <div className="truncate text-sm text-text">{shown.name}</div>
            <div className="truncate text-[10px] text-text-tertiary">
              {t('BLOCKS.MEMBER_COUNT', { count: block.members.length })}
              {block.origin === 'system' && ` · ${t('BLOCKS.ORIGIN_SYSTEM')}`}
            </div>
          </div>
          {block.origin === 'tenant' && (
            <button
              type="button"
              onClick={(e) => {
                e.stopPropagation();
                e.preventDefault();
                setEditing(true);
              }}
              aria-label={t('BLOCKS.EDIT', { name: shown.name })}
              className="nodrag rounded p-0.5 text-text-tertiary opacity-0 transition-opacity group-hover:opacity-100 hover:text-text focus-visible:opacity-100"
            >
              <Pencil className="h-3.5 w-3.5" />
            </button>
          )}
          {block.origin === 'tenant' && (
            <button
              type="button"
              onClick={onDelete}
              aria-label={t('BLOCKS.DELETE', { name: shown.name })}
              className="nodrag rounded p-0.5 text-text-tertiary opacity-0 transition-opacity group-hover:opacity-100 hover:text-danger focus-visible:opacity-100"
            >
              <Trash2 className="h-3.5 w-3.5" />
            </button>
          )}
        </div>
      </Tooltip>
    </>
  );
});
BlockItem.displayName = 'BlockItem';

// ---------------------------------------------------------------------------

function portLine(ports: BlockPort[]): string {
  if (ports.length === 0) return '—';
  return ports
    .map((p) => {
      const kind = primaryKind(toPort({ name: p.handle, kinds: p.kinds, label: p.label }));
      return `${p.label} (${kind})`;
    })
    .join(', ');
}

const BlockHoverCard = memo(({ block }: { block: Block }) => {
  const { t } = useI18n('workflows');
  return (
    <div className="w-72 space-y-2 p-2 text-left">
      <div className="flex items-start gap-2">
        <span
          aria-hidden
          className="mt-px flex h-5 w-5 flex-shrink-0 items-center justify-center rounded"
          style={{
            backgroundColor: KIND_COLORS[primaryKind(toPort({ name: 'b', kinds: ['data'] }))],
          }}
        >
          <Boxes className="h-3 w-3 text-text-on-primary" />
        </span>
        <div className="min-w-0">
          <div className="text-xs font-semibold text-text">{block.name}</div>
          {block.description && (
            <p className="mt-0.5 text-[11px] leading-snug text-text-secondary">
              {block.description}
            </p>
          )}
        </div>
      </div>
      <dl className="space-y-0.5 text-[11px] leading-snug">
        <div className="flex gap-1.5">
          <dt className="flex-shrink-0 font-medium text-text-secondary">
            {t('CANVAS.NODE_NEEDS')}
          </dt>
          <dd className="min-w-0 text-text">{portLine(block.inputs)}</dd>
        </div>
        <div className="flex gap-1.5">
          <dt className="flex-shrink-0 font-medium text-text-secondary">
            {t('CANVAS.NODE_GIVES')}
          </dt>
          <dd className="min-w-0 text-text">{portLine(block.outputs)}</dd>
        </div>
      </dl>
      <div className="border-t border-surface-overlay pt-1.5">
        <div className="text-[10px] font-medium uppercase tracking-wide text-text-tertiary">
          {t('BLOCKS.MEMBERS')}
        </div>
        <ol className="mt-0.5 space-y-0.5">
          {block.members.map((m) => (
            <li key={m.memberId} className="flex items-baseline gap-1.5 text-[11px]">
              <span className="truncate text-text">{m.label || m.nodeType}</span>
              <code className="ml-auto flex-shrink-0 font-mono text-[9px] text-text-tertiary">
                {m.nodeType}@{m.version}
              </code>
            </li>
          ))}
        </ol>
      </div>
    </div>
  );
});
BlockHoverCard.displayName = 'BlockHoverCard';
