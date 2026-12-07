/**
 * BlockGroupNode and BlockProxyNode — the two faces of a block on the canvas.
 *
 * Expanded, a block is a labelled box behind its members: the authoring-time
 * sibling of the wave box the replay canvas draws around a runtime Parallel.
 * Decorative and pointer-transparent, except for the label pill, which is the
 * collapse control.
 *
 * Collapsed, a block is one proxy node standing in for its members. Its input
 * handles are the block's Needs and its outputs its Gives, each rendered with
 * the same kind glyph and chip a real port has, so an edge landing on the proxy
 * reads exactly like an edge landing on a node. Handle ids encode
 * `<memberId>::<handle>`, which is how a connection made here resolves back to
 * the member it really belongs to (see `resolveProxyConnection`).
 *
 * Both are DERIVED nodes: neither exists in the store, and neither is
 * serialized. See `utils/blockGrouping.ts`.
 */

import { memo } from 'react';
import { Handle, Position, type NodeProps } from '@xyflow/react';
import { Boxes, ChevronsDownUp, ChevronsUpDown, Trash2, Ungroup } from 'lucide-react';
import { clsx } from 'clsx';
import { useI18n } from '@/i18n';
import { KIND_COLORS, KIND_ICONS, primaryKind, toPort } from '../config/handleKinds';
import type { ProxyPort } from '../utils/blockGrouping';
import { BlockPresetControl } from './BlockPresetControl';

// ---------------------------------------------------------------------------

export interface BlockGroupNodeData extends Record<string, unknown> {
  blockInstanceId: string;
  name: string;
  memberCount: number;
  width: number;
  height: number;
  sourceBlockId?: string;
  onToggle: (blockInstanceId: string) => void;
  onDelete?: (blockInstanceId: string) => void;
  onUngroup?: (blockInstanceId: string) => void;
}

export const BlockGroupNode = memo(function BlockGroupNode({ data }: NodeProps) {
  const { blockInstanceId, width, height } = data as BlockGroupNodeData;
  return (
    <div
      style={{ width, height, pointerEvents: 'none' }}
      className="rounded-2xl border-2 border-dashed border-[var(--color-secondary)]/50 bg-[var(--color-secondary)]/[0.04]"
      data-testid="canvas-block-group"
      data-block-instance={blockInstanceId}
    ></div>
  );
});

// ---------------------------------------------------------------------------

/**
 * The label bar of an expanded block: name, collapse, preset chip, ungroup and
 * delete. Its own node, stacked above every node, so another block overlapping
 * this one can never cover its controls.
 */
export const BlockLabelNode = memo(function BlockLabelNode({ data }: NodeProps) {
  const { t } = useI18n('workflows');
  const {
    blockInstanceId,
    sourceBlockId,
    name,
    memberCount,
    width,
    onToggle,
    onDelete,
    onUngroup,
  } = data as BlockGroupNodeData;
  return (
    <div
      style={{ width, pointerEvents: 'none' }}
      className="flex justify-center"
      data-testid="canvas-block-label"
      data-block-instance={blockInstanceId}
    >
      <button
        type="button"
        style={{ pointerEvents: 'auto' }}
        onClick={() => onToggle(blockInstanceId)}
        aria-label={t('BLOCKS.COLLAPSE', { name })}
        className={clsx(
          'nodrag nopan inline-flex items-center gap-1.5 rounded-full border px-3 py-0.5 shadow-sm',
          'border-[var(--color-secondary)]/60 bg-surface-overlay text-xs font-semibold text-text',
          'hover:border-[var(--color-secondary)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-primary)]'
        )}
      >
        <Boxes className="h-3 w-3 text-[var(--color-secondary)]" />
        {name}
        <span className="font-mono text-[10px] font-normal text-text-tertiary">
          {t('BLOCKS.MEMBER_COUNT', { count: memberCount })}
        </span>
        <ChevronsDownUp className="h-3 w-3 text-text-tertiary" />
      </button>
      <BlockPresetControl
        blockInstanceId={blockInstanceId}
        sourceBlockId={sourceBlockId}
        readOnly={!onDelete}
        className="ml-1"
      />
      {(onDelete || onUngroup) && (
        <BlockActions
          blockInstanceId={blockInstanceId}
          name={name}
          memberCount={memberCount}
          onDelete={onDelete}
          onUngroup={onUngroup}
          className="ml-1 rounded-full border border-[var(--color-secondary)]/60 bg-surface-overlay px-1 py-0.5 shadow-sm"
        />
      )}
    </div>
  );
});

// ---------------------------------------------------------------------------

export interface BlockProxyNodeData extends Record<string, unknown> {
  blockInstanceId: string;
  name: string;
  memberCount: number;
  inputs: ProxyPort[];
  outputs: ProxyPort[];
  sourceBlockId?: string;
  onToggle: (blockInstanceId: string) => void;
  onDelete?: (blockInstanceId: string) => void;
  onUngroup?: (blockInstanceId: string) => void;
}

const ROW_H = 24;

export const BlockProxyNode = memo(function BlockProxyNode({ data, selected }: NodeProps) {
  const { t } = useI18n('workflows');
  const {
    blockInstanceId,
    sourceBlockId,
    name,
    memberCount,
    inputs,
    outputs,
    onToggle,
    onDelete,
    onUngroup,
  } = data as BlockProxyNodeData;
  const rows = Math.max(inputs.length, outputs.length, 1);

  return (
    <div
      className={clsx(
        'relative min-w-[260px] rounded-2xl border-2 bg-[var(--wf-node-bg)] surface-backdrop shadow-[0_8px_32px_var(--wf-node-shadow)]',
        selected ? 'border-[var(--color-primary)]' : 'border-[var(--color-secondary)]/60'
      )}
      data-testid="canvas-block-proxy"
      data-block-instance={blockInstanceId}
    >
      {/* Header — block icon, name, member count, expand control. */}
      <div className="flex items-center gap-2 px-3 py-2">
        <span className="flex h-7 w-7 flex-shrink-0 items-center justify-center rounded-lg bg-[var(--color-secondary)]/15">
          <Boxes className="h-4 w-4 text-[var(--color-secondary)]" />
        </span>
        <div className="min-w-0 flex-1">
          <div className="truncate text-sm font-semibold text-wf-text-primary">{name}</div>
          <div className="font-mono text-[9px] leading-none text-wf-text-muted">
            {t('BLOCKS.COLLAPSED_HINT', { count: memberCount })}
          </div>
        </div>
        <BlockPresetControl
          blockInstanceId={blockInstanceId}
          sourceBlockId={sourceBlockId}
          readOnly={!onDelete}
        />
        <BlockActions
          blockInstanceId={blockInstanceId}
          name={name}
          memberCount={memberCount}
          onDelete={onDelete}
          onUngroup={onUngroup}
        />
        <button
          type="button"
          onClick={() => onToggle(blockInstanceId)}
          aria-label={t('BLOCKS.EXPAND', { name })}
          className="nodrag rounded-md p-0.5 text-wf-text-muted hover:bg-[var(--surface-bg-hover)] hover:text-wf-text-primary focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-primary)]"
        >
          <ChevronsUpDown className="h-4 w-4" />
        </button>
      </div>

      {/* Ports — the block's Needs on the left, Gives on the right, one row each,
          drawn with the same glyph and chip a member's port would show. */}
      <div className="border-t border-[var(--surface-border)] py-1">
        {Array.from({ length: rows }, (_, i) => {
          const input = inputs[i];
          const output = outputs[i];
          return (
            <div
              key={i}
              className="relative grid grid-cols-2 items-center gap-2 px-2"
              style={{ height: ROW_H }}
            >
              <div className="flex min-w-0 items-center gap-1">
                {input && <PortCell port={input} side="left" />}
              </div>
              <div className="flex min-w-0 items-center justify-end gap-1">
                {output && <PortCell port={output} side="right" />}
              </div>
            </div>
          );
        })}
      </div>
    </div>
  );
});

function PortCell({ port, side }: { port: ProxyPort; side: 'left' | 'right' }) {
  const descriptor = toPort({ name: port.handle, kinds: port.kinds, label: port.label });
  const kind = primaryKind(descriptor);
  const Icon = KIND_ICONS[kind];
  const color = KIND_COLORS[kind];
  const label = (
    <>
      <Icon aria-hidden className="h-2.5 w-2.5 flex-shrink-0" style={{ color }} />
      <span className="truncate text-[10px] leading-none text-wf-text-secondary">{port.label}</span>
      <span
        className="flex-shrink-0 rounded-full px-1 font-mono text-[8px] leading-3"
        style={{ backgroundColor: `color-mix(in srgb, ${color} 20%, transparent)`, color }}
      >
        {descriptor.shape ?? kind}
      </span>
    </>
  );
  return (
    <>
      <Handle
        type={side === 'left' ? 'target' : 'source'}
        position={side === 'left' ? Position.Left : Position.Right}
        id={port.id}
        className="!border-wf-handle-border"
        style={{ top: '50%', backgroundColor: color, width: 12, height: 12, borderWidth: 2 }}
      />
      {side === 'left' ? (
        <span className="flex min-w-0 items-center gap-1 pl-1">{label}</span>
      ) : (
        <span className="flex min-w-0 items-center justify-end gap-1 pr-1">{label}</span>
      )}
    </>
  );
}

/**
 * Ungroup and delete — the same two actions on both faces of a block. Delete
 * names how many nodes it removes, because "delete the block" and "delete these
 * three nodes" are the same act and the label should not suggest otherwise. Both
 * are one undo step.
 */
function BlockActions({
  blockInstanceId,
  name,
  memberCount,
  onDelete,
  onUngroup,
  className,
}: {
  blockInstanceId: string;
  name: string;
  memberCount: number;
  onDelete?: (id: string) => void;
  onUngroup?: (id: string) => void;
  className?: string;
}) {
  const { t } = useI18n('workflows');
  if (!onDelete && !onUngroup) return null;
  const btn =
    'nodrag nopan rounded-md p-0.5 text-wf-text-muted focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-primary)]';
  return (
    <span
      className={clsx('inline-flex items-center gap-0.5', className)}
      style={{ pointerEvents: 'auto' }}
    >
      {onUngroup && (
        <button
          type="button"
          onClick={(e) => {
            e.stopPropagation();
            onUngroup(blockInstanceId);
          }}
          aria-label={t('BLOCKS.UNGROUP', { name })}
          title={t('BLOCKS.UNGROUP', { name })}
          className={clsx(btn, 'hover:bg-[var(--surface-bg-hover)] hover:text-wf-text-primary')}
        >
          <Ungroup className="h-3.5 w-3.5" />
        </button>
      )}
      {onDelete && (
        <button
          type="button"
          onClick={(e) => {
            e.stopPropagation();
            onDelete(blockInstanceId);
          }}
          aria-label={t('BLOCKS.DELETE_BLOCK', { name, count: memberCount })}
          title={t('BLOCKS.DELETE_BLOCK', { name, count: memberCount })}
          className={clsx(btn, 'hover:bg-danger/10 hover:text-danger')}
        >
          <Trash2 className="h-3.5 w-3.5" />
        </button>
      )}
    </span>
  );
}
