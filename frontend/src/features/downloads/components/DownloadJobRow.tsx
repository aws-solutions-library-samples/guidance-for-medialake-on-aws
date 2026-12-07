/**
 * One download job: name, state, progress, and the action that state allows.
 *
 * Shared by the Bin panel's Activity side and the profile page's download history, so a
 * job reads the same wherever the user finds it, including after they dismissed its
 * notification.
 */

import { clsx } from 'clsx';
import {
  AlertTriangle,
  Archive,
  CheckCircle2,
  Download,
  Loader2,
  RotateCcw,
  X,
} from 'lucide-react';
import { Button } from '@/config/design-system';
import { ProgressBar, Tooltip } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { formatDateTime } from '@/shared/utils/format';
import { formatBytes } from '../utils/format';
import { jobProgress } from '../utils/progress';
import type { DownloadJob } from '../types';

export interface DownloadJobRowProps {
  job: DownloadJob;
  onDownload: (job: DownloadJob) => void;
  onRestore?: (job: DownloadJob) => void;
  onRemove: (job: DownloadJob) => void;
  canRestore: boolean;
  isBusy?: boolean;
  highlighted?: boolean;
}

function StateIcon({ job }: { job: DownloadJob }) {
  switch (job.state) {
    case 'ready':
      return <CheckCircle2 className="w-4 h-4 text-success" aria-hidden="true" />;
    case 'failed':
      return <AlertTriangle className="w-4 h-4 text-danger" aria-hidden="true" />;
    case 'restore_required':
    case 'restoring':
      return <Archive className="w-4 h-4 text-warning" aria-hidden="true" />;
    case 'expired':
    case 'cancelled':
      return <X className="w-4 h-4 text-text-tertiary" aria-hidden="true" />;
    default:
      return <Loader2 className="w-4 h-4 animate-spin text-primary" aria-hidden="true" />;
  }
}

export function DownloadJobRow({
  job,
  onDownload,
  onRestore,
  onRemove,
  canRestore,
  isBusy = false,
  highlighted = false,
}: DownloadJobRowProps) {
  const { t, i18n } = useI18n('assets');
  const progress = jobProgress(job);
  const volumes = job.volumes?.length ?? 0;

  return (
    <li
      data-highlighted={highlighted ? 'true' : undefined}
      aria-current={highlighted ? 'true' : undefined}
      className={clsx(
        'flex flex-col gap-1.5 rounded-lg px-2 py-2',
        highlighted ? 'bg-primary/10 ring-1 ring-primary/40' : 'hover:bg-surface/40'
      )}
      data-testid={`download-job-${job.jobId}`}
    >
      <div className="flex items-center gap-2">
        <StateIcon job={job} />
        <div className="min-w-0 flex-1">
          <span className="block truncate text-sm text-text" title={job.name}>
            {job.name}
          </span>
          <span className="block text-xs text-text-tertiary">
            {job.state === 'rendering' && job.renderTotal
              ? t('DOWNLOADS.RENDERING_PROGRESS', {
                  done: (job.renderDone ?? 0) + (job.renderFailed ?? 0),
                  total: job.renderTotal,
                })
              : t(`DOWNLOADS.STATE.${job.state.toUpperCase()}`)}
            {' · '}
            {t('DOWNLOADS.FILE_COUNT', { count: job.fileCount })}
            {' · '}
            {formatBytes(job.totalBytes, i18n.language)}
            {job.state === 'ready' && job.expiresAt
              ? ` · ${t('DOWNLOADS.EXPIRES', { date: formatDateTime(job.expiresAt) })}`
              : ''}
          </span>
          {job.state === 'failed' && job.errorMessage && (
            <span className="block text-xs text-danger">{job.errorMessage}</span>
          )}
        </div>

        {job.state === 'ready' && (
          <Button
            size="sm"
            variant="primary"
            onPress={() => onDownload(job)}
            isDisabled={isBusy}
            aria-label={t('DOWNLOADS.DOWNLOAD_NAMED', { name: job.name })}
            data-testid={`download-job-download-${job.jobId}`}
          >
            <Download className="w-3.5 h-3.5" aria-hidden="true" />
            {volumes > 1
              ? t('DOWNLOADS.DOWNLOAD_PARTS', { count: volumes })
              : t('ACTIONS.DOWNLOAD')}
          </Button>
        )}
        {job.state === 'restore_required' && onRestore && (
          <Tooltip>
            <Tooltip.Trigger>
              <Button
                size="sm"
                variant="secondary"
                onPress={() => onRestore(job)}
                isDisabled={!canRestore || isBusy}
                data-testid={`download-job-restore-${job.jobId}`}
              >
                <RotateCcw className="w-3.5 h-3.5" aria-hidden="true" />
                {t('DOWNLOADS.RESTORE')}
              </Button>
            </Tooltip.Trigger>
            <Tooltip.Content>
              {canRestore ? t('DOWNLOADS.RESTORE_HINT') : t('DOWNLOADS.RESTORE_FORBIDDEN')}
            </Tooltip.Content>
          </Tooltip>
        )}
        <Button
          size="sm"
          variant="ghost"
          onPress={() => onRemove(job)}
          isDisabled={isBusy}
          aria-label={job.isActive ? t('DOWNLOADS.CANCEL') : t('DOWNLOADS.REMOVE')}
          data-testid={`download-job-remove-${job.jobId}`}
        >
          <X className="w-3.5 h-3.5" aria-hidden="true" />
        </Button>
      </div>
      {progress !== null && (
        <ProgressBar value={progress} aria-label={t('DOWNLOADS.PROGRESS', { name: job.name })} />
      )}
    </li>
  );
}
