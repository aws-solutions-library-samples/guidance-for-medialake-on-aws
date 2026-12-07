/**
 * useNodeVersionUpdate — fetch a target node version, plan it for every step of the
 * type, and ask once before anything is staged.
 *
 * Shared by the canvas update badge, which applies the plan to the canvas directly, and
 * the panel's Change Log, which stages it in the draft for Save. Declining, or a target
 * that cannot be fetched, stages nothing.
 */

import { useQueryClient } from '@tanstack/react-query';
import { toast } from '@/shared/components/ui/primitives';
import { confirm } from '@/shared/components/feedback';
import { useI18n } from '@/i18n';
import { logger } from '@/utils/logger';
import { nodeVersionQueryOptions } from '../api/nodeHooks';
import type { NodeVersion } from '../api/nodeTypes';
import { useWorkflowStore } from '../store';
import { planVersionUpdate, type VersionUpdatePlan } from '../components/node-panel/versionUpdate';

export interface ConfirmedUpdate {
  target: NodeVersion;
  plan: VersionUpdatePlan;
}

export function useNodeVersionUpdate() {
  const { t } = useI18n('workflows');
  const queryClient = useQueryClient();

  /** Resolves to the confirmed plan, or `null` when declined or the target cannot load. */
  return async (nodeId: string, version: string): Promise<ConfirmedUpdate | null> => {
    let target: NodeVersion;
    try {
      target = await queryClient.fetchQuery(nodeVersionQueryOptions(nodeId, version));
    } catch (error) {
      logger.warn('Node update: target version fetch failed', { nodeId, version, error });
      toast.error(t('NODE_PANEL.CHANGELOG.LOAD_TARGET_ERROR', { version }));
      return null;
    }
    const { nodes, edges } = useWorkflowStore.getState();
    const plan = planVersionUpdate(target, { nodes: nodes as never, edges });
    const node = target.title;
    const removedNames = [...new Set(plan.commit.versionUpdates.flatMap((u) => u.removeParams))];
    const ok = await confirm({
      title: t('NODE_PANEL.CHANGELOG.CONFIRM_TITLE', { node, version }),
      message: (
        <div className="flex flex-col gap-2 text-sm">
          <p>{t('NODE_PANEL.CHANGELOG.UPDATES_STEPS', { count: plan.steps, node })}</p>
          {plan.breaking && <p>{t('NODE_PANEL.CHANGELOG.BREAKING_NOTICE', { version })}</p>}
          {removedNames.length > 0 && (
            <p>
              {t('NODE_PANEL.CHANGELOG.REMOVES_PARAMS', {
                version,
                names: removedNames.join(', '),
              })}
            </p>
          )}
          {plan.dropped.length > 0 && (
            <ul className="list-disc pl-5">
              {plan.dropped.map((d) => (
                <li key={d.edgeId}>
                  {t('NODE_PANEL.CHANGELOG.DROPS_LINK', { from: d.from, to: d.to })}
                </li>
              ))}
            </ul>
          )}
        </div>
      ),
      confirmLabel: t('NODE_PANEL.CHANGELOG.CONFIRM'),
      tone: plan.breaking || plan.dropped.length > 0 ? 'danger' : 'default',
    });
    return ok ? { target, plan } : null;
  };
}
