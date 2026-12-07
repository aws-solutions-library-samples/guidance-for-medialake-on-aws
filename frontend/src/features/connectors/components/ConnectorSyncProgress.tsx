/**
 * ConnectorSyncProgress — live sync job progress + cancel.
 *
 * Polls the active sync job's status and renders a progress bar, phase, and a Cancel action.
 * Rendered only while a sync is in flight; clears itself when the job reaches a terminal state.
 */

import { useEffect } from 'react';
import { Button, ProgressBar, Spinner, Surface } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { logger } from '@/utils/logger';
import { useCancelSync, useSyncJobStatus } from '../api';

export interface ConnectorSyncProgressProps {
  connectorId: string;
  jobId: string;
  onDone?: () => void;
}

const TERMINAL = new Set(['completed', 'failed', 'cancelled']);

export function ConnectorSyncProgress({ connectorId, jobId, onDone }: ConnectorSyncProgressProps) {
  const { t } = useI18n(['settings', 'common']);
  const { data: job, isLoading } = useSyncJobStatus(connectorId, jobId);
  const cancelSync = useCancelSync();

  const isTerminal = job ? TERMINAL.has(job.status) : false;

  // Notify the parent once the job reaches a terminal state (never during render).
  useEffect(() => {
    if (isTerminal) onDone?.();
  }, [isTerminal, onDone]);

  if (isLoading && !job) {
    // Rendered inside the detail page's glass tab container — `raised` keeps
    // it a flat elevated tier instead of glass-on-glass.
    return (
      <Surface variant="raised" className="flex justify-center p-4">
        <Spinner size="sm" />
      </Surface>
    );
  }
  if (!job) return null;

  const handleCancel = () => {
    cancelSync.mutate(
      { connectorId, jobId },
      { onError: (err) => logger.error('[ConnectorSyncProgress] Cancel failed', { error: err }) }
    );
  };

  return (
    <Surface variant="raised" className="space-y-3 p-4">
      <div className="flex items-center justify-between">
        <div>
          <p className="text-sm font-medium text-text">{t('CONNECTORS.DETAIL.SYNC_IN_PROGRESS')}</p>
          <p className="text-xs text-text-secondary">
            {t(`CONNECTORS.DETAIL.SYNC_PHASE.${job.status.toUpperCase()}`, {
              defaultValue: job.status,
            })}
            {job.statusMessage ? ` — ${job.statusMessage}` : ''}
          </p>
        </div>
        {!isTerminal ? (
          <Button
            size="sm"
            variant="ghost"
            onPress={handleCancel}
            isPending={cancelSync.isPending}
            isDisabled={cancelSync.isPending}
            className="border-danger/40 text-danger"
            aria-label={t('CONNECTORS.DETAIL.CANCEL_SYNC')}
          >
            {t('CONNECTORS.DETAIL.CANCEL_SYNC')}
          </Button>
        ) : null}
      </div>
      <ProgressBar
        value={job.progressPct}
        aria-label={t('CONNECTORS.DETAIL.SYNC_IN_PROGRESS')}
        className="w-full"
      />
      <p className="text-right text-xs text-text-secondary">{Math.round(job.progressPct)}%</p>
    </Surface>
  );
}
