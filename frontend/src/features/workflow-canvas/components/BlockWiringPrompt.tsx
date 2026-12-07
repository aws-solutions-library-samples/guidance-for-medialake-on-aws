/**
 * BlockWiringPrompt — "this block needs N connections" right after a drop.
 *
 * One row per Need (an input nothing inside the block feeds), each with the most
 * likely upstream output pre-selected (see `planBlockWiring`). "Connect" draws
 * every chosen edge as ONE undo step; "Skip" leaves them for the user — the save
 * will name any still missing. A Need with no compatible output on the canvas
 * says so instead of offering something wrong.
 *
 * Floats on the overlay tier, portalled to `body` like the other canvas cards,
 * so it is never painted under a node.
 */

import { useMemo, useState } from 'react';
import { createPortal } from 'react-dom';
import { Cable, X } from 'lucide-react';
import { clsx } from 'clsx';
import type { Edge } from '@xyflow/react';
import { Button, Select, SelectItem } from '@/shared/components/ui/primitives';
import { surfaceClasses } from '@/config/surface';
import { useI18n } from '@/i18n';
import type { BlockNeed } from '../utils/blockWiring';

const NONE = '__none';

export interface BlockWiringPromptProps {
  blockName: string;
  needs: BlockNeed[];
  /** Screen position the prompt opens beside. */
  at: { x: number; y: number };
  onConnect: (edges: Edge[]) => void;
  onDismiss: () => void;
}

export function BlockWiringPrompt({
  blockName,
  needs,
  at,
  onConnect,
  onDismiss,
}: BlockWiringPromptProps) {
  const { t } = useI18n('workflows');
  const [choice, setChoice] = useState<Record<string, string>>(() =>
    Object.fromEntries(
      needs.map((n) => {
        const best = n.candidates[0];
        return [`${n.memberId}::${n.handle}`, best ? `${best.nodeId}::${best.handle}` : NONE];
      })
    )
  );

  const edges = useMemo<Edge[]>(
    () =>
      needs.flatMap((n) => {
        const picked = choice[`${n.memberId}::${n.handle}`];
        if (!picked || picked === NONE) return [];
        const [source, sourceHandle] = picked.split('::');
        return [
          {
            id: `${source}-${sourceHandle}-${n.memberId}-${n.handle}`,
            source,
            sourceHandle,
            target: n.memberId,
            targetHandle: n.handle,
          },
        ];
      }),
    [needs, choice]
  );

  const style = {
    position: 'fixed' as const,
    left: Math.max(8, Math.min(at.x, window.innerWidth - 360 - 8)),
    top: Math.max(8, Math.min(at.y, window.innerHeight - 80 - needs.length * 64)),
    width: 360,
  };

  return createPortal(
    <div
      role="dialog"
      aria-label={t('BLOCKS.WIRE_TITLE', { name: blockName })}
      className={clsx(surfaceClasses('overlay', { rounded: 'xl' }), 'z-floating p-3')}
      style={style}
    >
      <div className="flex items-start gap-2">
        <Cable className="mt-0.5 h-4 w-4 flex-shrink-0 text-[var(--color-secondary)]" aria-hidden />
        <div className="min-w-0 flex-1">
          <div className="text-sm font-semibold text-text">
            {t('BLOCKS.WIRE_TITLE', { name: blockName })}
          </div>
          <p className="mt-0.5 text-xs text-text-secondary">
            {t('BLOCKS.WIRE_DESCRIPTION', { count: needs.length })}
          </p>
        </div>
        <button
          type="button"
          onClick={onDismiss}
          aria-label={t('CANVAS.CLOSE')}
          className="rounded p-0.5 text-text-tertiary hover:text-text"
        >
          <X className="h-4 w-4" />
        </button>
      </div>

      <ul className="mt-3 space-y-2">
        {needs.map((n) => {
          const key = `${n.memberId}::${n.handle}`;
          const items = [
            ...n.candidates.map((c) => ({
              id: `${c.nodeId}::${c.handle}`,
              label: `${c.nodeLabel} → ${c.handleLabel}${c.exact ? '' : ` (${t('BLOCKS.WIRE_ANY')})`}`,
            })),
            { id: NONE, label: t('BLOCKS.WIRE_LEAVE') },
          ];
          return (
            <li key={key}>
              {n.candidates.length === 0 ? (
                <div className="text-xs">
                  <div className="font-medium text-text">
                    {n.memberLabel} · {n.handleLabel}
                  </div>
                  <p className="text-text-secondary">{t('BLOCKS.WIRE_NOTHING_FITS')}</p>
                </div>
              ) : (
                <Select
                  label={`${n.memberLabel} · ${n.handleLabel}`}
                  items={items}
                  selectedKey={choice[key]}
                  onSelectionChange={(k) => setChoice((prev) => ({ ...prev, [key]: String(k) }))}
                >
                  {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
                </Select>
              )}
            </li>
          );
        })}
      </ul>

      <div className="mt-3 flex justify-end gap-2">
        <Button variant="ghost" size="sm" onPress={onDismiss}>
          {t('BLOCKS.WIRE_SKIP')}
        </Button>
        <Button
          variant="primary"
          size="sm"
          onPress={() => onConnect(edges)}
          isDisabled={edges.length === 0}
        >
          {t('BLOCKS.WIRE_CONNECT', { count: edges.length })}
        </Button>
      </div>
    </div>,
    document.body
  );
}
