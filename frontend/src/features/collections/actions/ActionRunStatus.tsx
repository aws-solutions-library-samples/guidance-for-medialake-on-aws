/**
 * ActionRunStatus: a drawer that follows what a collection action started.
 *
 * It reuses the pipeline run components instead of drawing its own status: a single run shows
 * the execution status badge (polled while it runs) with a link to the execution page, and a
 * bulk selection shows the run group's live counts (`RunGroupProgress`).
 */

import { Link } from '@/shared/components/navigation/spaceLinks';
import { ExternalLink } from 'lucide-react';
import { Dialog, Skeleton } from '@/shared/components/ui/primitives';
import { ExecutionStatusBadge } from '@/features/pipelines/components/ExecutionStatusBadge';
import { useExecution } from '@/features/pipelines/api/executions';
import { RunGroupProgress } from '@/features/asset-bin/components/RunGroupProgress';
import { useI18n } from '@/i18n';
import type { ActionRunOutcome } from './useCollectionActions';

/** Poll an unfinished execution this often (ms). */
const EXECUTION_POLL_MS = 3000;

export interface ActionRunStatusProps {
  /** The started run to follow. Null closes the drawer. */
  outcome: Extract<ActionRunOutcome, { kind: 'execution' | 'runGroup' }> | null;
  /** The action's display label, shown as the drawer title. */
  label: string;
  onClose: () => void;
}

export function ActionRunStatus({ outcome, label, onClose }: ActionRunStatusProps) {
  const { t } = useI18n(['collections', 'common']);
  return (
    <Dialog
      isOpen={outcome !== null}
      onClose={onClose}
      placement="right"
      size="md"
      aria-label={t('ACTION_RUN.TITLE', { action: label })}
    >
      {outcome && (
        <div className="space-y-4" data-testid="action-run-status">
          <h2 className="text-lg font-semibold text-[var(--color-text)]">
            {t('ACTION_RUN.TITLE', { action: label })}
          </h2>
          {outcome.kind === 'execution' ? (
            <ExecutionStatus executionId={outcome.executionId} />
          ) : (
            <RunGroupProgress
              hideTitle
              activeRunGroup={{
                runGroupId: outcome.runGroupId,
                pipelineId:
                  outcome.action.target.kind === 'pipeline' ? outcome.action.target.pipelineId : '',
                pipelineName: label,
                totalSubjects: outcome.totalSubjects,
              }}
            />
          )}
        </div>
      )}
    </Dialog>
  );
}

function ExecutionStatus({ executionId }: { executionId: string }) {
  const { t } = useI18n(['collections', 'common']);
  const { data, isError } = useExecution(executionId, {
    refetchInterval: (query) =>
      query.state.data?.status === 'running' ? EXECUTION_POLL_MS : false,
    retry: 3,
  });

  return (
    <div className="space-y-3">
      {data ? (
        <div className="flex items-center gap-2">
          <span className="text-sm text-[var(--color-text)]">{data.pipelineName}</span>
          <ExecutionStatusBadge status={data.status} />
        </div>
      ) : isError ? (
        <p className="text-sm text-status-error-text">{t('ACTION_RUN.STATUS_UNAVAILABLE')}</p>
      ) : (
        <Skeleton variant="rectangular" height="24px" />
      )}
      <Link
        to="/workflows/executions"
        search={{ executionId }}
        className="inline-flex items-center gap-1 text-sm underline"
        data-testid="action-run-link"
      >
        {t('ACTION_RUN.VIEW_EXECUTION')}
        <ExternalLink className="h-3.5 w-3.5" aria-hidden="true" />
      </Link>
    </div>
  );
}
