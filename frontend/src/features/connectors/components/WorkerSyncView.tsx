/**
 * WorkerSyncView: one sync run by the connector's own worker (a poll type that declares
 * `sync`), in the connector's Sync History.
 *
 * The worker walks the remote system itself and reports counts, failures and the end;
 * there is no S3 Batch job, work queue, consumer or log stream, and those routes answer
 * 409 for it, so none of those panels is shown. What is left is the progress the worker
 * reported, its message, and the failed objects with Retry.
 */
import { Spinner } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { useSyncJobStatus } from '../api';
import { syncObjectCounts } from '../model/syncObjects';
import { SyncFailures } from './SyncFailures';

export interface WorkerSyncViewProps {
  connectorId: string;
  jobId: string;
  /** The sync's history stats (`objectsProcessed`, `objectsTotal`, `errors`). */
  stats: Record<string, number | undefined>;
}

const fmt = (n: number) => n.toLocaleString('en-US');

export function WorkerSyncView({ connectorId, jobId, stats }: WorkerSyncViewProps) {
  const { t } = useI18n(['settings', 'common']);
  const { data: job, isLoading } = useSyncJobStatus(connectorId, jobId);
  const counts = syncObjectCounts(stats);
  const pct = counts.total ? Math.min(100, Math.round((counts.processed / counts.total) * 100)) : 0;

  return (
    <div className="space-y-3 p-3 bg-surface-bg rounded-lg" data-testid="sync-worker-view">
      <p className="text-xs text-text-secondary">{t('CONNECTORS.SYNC_LIVE.WORKER_NOTE')}</p>
      <div data-testid="sync-progress" className="space-y-1">
        <div className="flex items-center justify-between text-xs">
          <span className="text-text">
            {t('CONNECTORS.SYNC_LIVE.PROCESSED')}: {fmt(counts.processed)} / {fmt(counts.total)} (
            {pct}%)
          </span>
          <span className="text-text-secondary">
            {t('CONNECTORS.SYNC_LIVE.ERRORS')}: {fmt(counts.errors)}
          </span>
        </div>
        <div className="h-1.5 w-full rounded bg-surface-variant overflow-hidden">
          <div className="h-full bg-primary" style={{ width: `${pct}%` }} />
        </div>
      </div>
      {isLoading && <Spinner size="sm" />}
      {job?.statusMessage && <p className="text-xs text-text-secondary">{job.statusMessage}</p>}
      <SyncFailures connectorId={connectorId} jobId={jobId} errorCount={counts.errors} />
    </div>
  );
}
