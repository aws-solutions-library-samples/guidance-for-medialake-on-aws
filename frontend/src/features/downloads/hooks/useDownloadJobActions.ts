/** The per-job actions the Activity list and the profile history share. */

import { useCallback } from 'react';
import { toast } from '@/shared/toast';
import { confirm } from '@/shared/components/feedback';
import { useI18n } from '@/i18n';
import { useCancelDownload } from '../api';
import { useDownloadsActions } from '../store/downloadsStore';
import { useDownloads } from './useDownloads';
import { currentFocus } from '../utils/focus';
import type { DownloadJob } from '../types';

export function useDownloadJobActions() {
  const { t } = useI18n('assets');
  const { deliver, canRestore } = useDownloads();
  const cancel = useCancelDownload();
  const { promptRestore } = useDownloadsActions();

  const onDownload = useCallback((job: DownloadJob) => void deliver(job.jobId), [deliver]);
  const onRestore = useCallback(
    (job: DownloadJob) => promptRestore({ kind: 'job', job, returnFocus: currentFocus() }),
    [promptRestore]
  );
  const onRemove = useCallback(
    async (job: DownloadJob) => {
      // Cancelling a job still in progress loses nothing the user cannot start again;
      // removing a READY download deletes the prepared zip, which took minutes to build
      // and may already have been shared as a link. Ask first, as every destructive
      // action does — the button's tooltip is not a safeguard.
      if (!job.isActive) {
        const confirmed = await confirm({
          title: t('DOWNLOADS.REMOVE_CONFIRM_TITLE'),
          message: t('DOWNLOADS.REMOVE_CONFIRM_MESSAGE', { name: job.name }),
          confirmLabel: t('DOWNLOADS.REMOVE_CONFIRM_ACTION'),
          tone: 'danger',
        });
        if (!confirmed) return;
      }
      cancel.mutate(job.jobId, {
        onError: () => toast.error(t('DOWNLOADS.REMOVE_FAILED')),
      });
    },
    [cancel, t]
  );

  return { onDownload, onRestore, onRemove, canRestore, isBusy: cancel.isPending };
}
