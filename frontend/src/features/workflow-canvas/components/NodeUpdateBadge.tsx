/**
 * NodeUpdateBadge — the per-node "newer version available / deprecated" nudge on
 * the canvas node header.
 *
 * Renders only when the canvas-level context found a nudge for this instance
 * (the Q4 gate and the "is it actually newer" decision already happened
 * upstream). Clicking it fetches the suggested version, plans it for every step of
 * the node type, and asks once: how many steps, whether the update is breaking, and
 * each link it removes. On confirm the version change, the dropped parameters and
 * pins and the removed links are one undo step, and the canvas is dirty; deploying is
 * the separate Deploy button.
 *
 * Glyph mirrors the shared chip: `CircleArrowUp` for an update, `AlertTriangle`
 * for a deprecation, warning tier throughout.
 */
import { AlertTriangle, CircleArrowUp } from 'lucide-react';

import { useI18n } from '@/i18n';
import type { UpdateAvailability } from '@/shared/api/updateAvailability';
import { Tooltip } from '@/shared/components/ui/primitives';

import { useNodeVersionUpdate } from '../hooks/useNodeVersionUpdate';
import { useWorkflowActions, useWorkflowStore } from '../store';

export interface NodeUpdateBadgeProps {
  /** This instance's canvas node id. */
  instanceId: string;
  /** The instance's update answer; the badge renders only when it nudges. */
  update: UpdateAvailability | undefined;
}

export function NodeUpdateBadge({ instanceId, update }: NodeUpdateBadgeProps) {
  const { t } = useI18n('workflows');
  const { applyPanelCommit } = useWorkflowActions();
  const confirmUpdate = useNodeVersionUpdate();
  const nodeType = useWorkflowStore(
    (s) => s.nodes.find((n) => n.id === instanceId)?.data.nodeId as string | undefined
  );

  const target = update?.latestVersion ?? update?.remedy?.suggestedVersion;
  const isDeprecated = !!update?.deprecated && update.state !== 'update_available';

  // Updating one step updates every step of its type, after one confirm that says how
  // many, whether it is breaking, and which links it removes.
  const onBump = async (e: React.MouseEvent) => {
    e.stopPropagation();
    if (!target || !nodeType) return;
    const confirmed = await confirmUpdate(nodeType, target);
    if (confirmed) applyPanelCommit(confirmed.plan.commit);
  };

  if (!update) return null;
  if (!isDeprecated && update.state !== 'update_available') return null;

  const Glyph = isDeprecated ? AlertTriangle : CircleArrowUp;
  const tooltip = isDeprecated
    ? t('CANVAS.NODE_UPDATE.DEPRECATED', { message: update.deprecationMessage ?? '' })
    : t('CANVAS.NODE_UPDATE.AVAILABLE', { version: target ?? '' });

  return (
    <Tooltip content={tooltip}>
      <button
        type="button"
        onClick={onBump}
        aria-label={tooltip}
        // `nodrag`/`nopan` so pressing the badge does not start a canvas drag.
        className="nodrag nopan mt-px flex h-4 w-4 flex-shrink-0 items-center justify-center rounded-full transition-opacity hover:opacity-80"
        style={{
          backgroundColor:
            'color-mix(in srgb, var(--tier-warning-raw) calc(var(--tier-fill-alpha) * 100%), transparent)',
        }}
        data-node-update-badge={isDeprecated ? 'deprecated' : 'update'}
      >
        <Glyph className="h-2.5 w-2.5" style={{ color: 'var(--tier-warning-raw)' }} />
      </button>
    </Tooltip>
  );
}
