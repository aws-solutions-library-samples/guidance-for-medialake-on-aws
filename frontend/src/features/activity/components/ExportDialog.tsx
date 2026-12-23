/**
 * ExportDialog
 *
 * Starts an asynchronous activity export (CSV or NDJSON) under the currently
 * applied filters, polls the job, and surfaces the download link when it
 * completes. The job (and its file) live 7 days; the download URL itself is
 * minted fresh by the server on every poll, so it is always valid when shown.
 */

import { useState } from 'react';
import { Download } from 'lucide-react';
import { useI18n } from '@/i18n';
import { logger } from '@/utils/logger';
import { Badge, Button, Dialog, Select, SelectItem, Spinner } from '@/config/design-system';
import {
  useActivityExportJob,
  useStartActivityExport,
  type ActivityExportFormat,
  type ActivityFilters,
} from '../api/activityHooks';

const FORMATS: ActivityExportFormat[] = ['csv', 'ndjson'];

interface ExportDialogProps {
  isOpen: boolean;
  onClose: () => void;
  /** The applied filters of the view — the export matches what the user sees. */
  filters: ActivityFilters;
}

export function ExportDialog({ isOpen, onClose, filters }: ExportDialogProps) {
  const { t } = useI18n(['settings', 'common']);
  const [format, setFormat] = useState<ActivityExportFormat>('csv');
  const [jobId, setJobId] = useState<string | null>(null);

  const startExport = useStartActivityExport();
  const { data: job } = useActivityExportJob(jobId);

  const handleStart = () => {
    startExport.mutate(
      { ...filters, format },
      {
        onSuccess: ({ jobId: createdJobId }) => setJobId(createdJobId),
        onError: (error) => logger.error('[ExportDialog] Export start failed', { error }),
      }
    );
  };

  const handleClose = () => {
    // Leave the job running server-side; a reopened dialog starts fresh.
    setJobId(null);
    startExport.reset();
    onClose();
  };

  const inFlight = startExport.isPending || job?.status === 'pending' || job?.status === 'running';

  return (
    <Dialog isOpen={isOpen} onClose={handleClose} size="sm" aria-label={t('ACTIVITY.EXPORT_TITLE')}>
      <h2 className="text-lg font-semibold text-[var(--color-text)]">
        {t('ACTIVITY.EXPORT_TITLE')}
      </h2>
      <p className="text-sm text-text-secondary mt-1">{t('ACTIVITY.EXPORT_DESC')}</p>

      <div className="mt-4">
        <Select
          label={t('ACTIVITY.EXPORT_FORMAT')}
          items={FORMATS.map((id) => ({ id }))}
          selectedKey={format}
          onSelectionChange={(key) => setFormat(key as ActivityExportFormat)}
          isDisabled={Boolean(jobId)}
        >
          {(item: { id: ActivityExportFormat }) => (
            <SelectItem id={item.id}>{item.id.toUpperCase()}</SelectItem>
          )}
        </Select>
      </div>

      <div className="mt-4 min-h-10" aria-live="polite">
        {startExport.isError ? (
          <p className="text-sm text-status-error-text">{t('ACTIVITY.EXPORT_START_FAILED')}</p>
        ) : job?.status === 'failed' ? (
          <p className="text-sm text-status-error-text">{t('ACTIVITY.EXPORT_FAILED')}</p>
        ) : job?.status === 'complete' ? (
          <div className="space-y-2">
            <p className="text-sm text-text">
              {t('ACTIVITY.EXPORT_READY', { count: job.rowCount ?? 0 })}
              {job.truncated ? (
                <Badge variant="warning" className="ml-2">
                  {t('ACTIVITY.EXPORT_TRUNCATED')}
                </Badge>
              ) : null}
            </p>
            {job.downloadUrl ? (
              <a
                href={job.downloadUrl}
                download
                className="inline-flex items-center gap-1.5 text-sm font-medium text-primary hover:underline"
              >
                <Download className="w-4 h-4" aria-hidden="true" />
                {t('common:ACTIONS.DOWNLOAD')}
              </a>
            ) : null}
          </div>
        ) : inFlight && jobId ? (
          <div className="flex items-center gap-2 text-sm text-text-secondary">
            <Spinner size="sm" />
            {t('ACTIVITY.EXPORT_RUNNING')}
          </div>
        ) : null}
      </div>

      <div className="flex justify-end gap-2 mt-6">
        <Button variant="ghost" onPress={handleClose}>
          {t('common:ACTIONS.CLOSE')}
        </Button>
        {job?.status !== 'complete' && (
          <Button variant="primary" onPress={handleStart} isDisabled={inFlight}>
            {t('common:ACTIONS.EXPORT')}
          </Button>
        )}
      </div>
    </Dialog>
  );
}
