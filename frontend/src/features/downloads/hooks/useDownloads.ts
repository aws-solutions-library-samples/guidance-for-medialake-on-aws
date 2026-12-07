/**
 * useDownloads — the one way any surface starts a download.
 *
 * `download(items, options)`:
 * * one readable file → the server answers with a presigned URL and the browser starts
 *   it immediately (no job);
 * * several files, a multi-file representation, or `includeMetadata` → a zip job. A toast
 *   says it is being prepared and offers "View in Activity" (the Bin panel's job list);
 *   the bell and a toast say when it is ready. The zip downloads when the user presses
 *   Download, never by itself, so no browser download is started without a click;
 * * a zip of the same selection that is still ready → it downloads at once (the user
 *   just asked for it);
 * * archived bytes → the server creates nothing and answers with the restore decision;
 *   the dialog shows the wait for each retrieval tier, and confirming resends the same
 *   request with that tier. Cancelling leaves nothing behind.
 * * the same request again while its job runs → the server hands back that job.
 *
 * Permission-gated: `canDownload` / `canRestore` come from CASL, and `download` is a
 * no-op without `assets:download` (callers grey the control out instead of hiding it).
 */

import { useCallback } from 'react';
import { useAbility } from '@casl/react';
import { AbilityContext } from '@/authorization/ability';
import { Actions, Subjects } from '@/authorization/constants';
import type { AppAbility } from '@/authorization/types';
import { ApiError } from '@/shared/api';
import { toast } from '@/shared/toast';
import { useI18n } from '@/i18n';
import { useMintDownloadUrls, useStartDownload } from '../api';
import { useAssetBinActions } from '@/features/asset-bin/store';
import { useDownloadsActions } from '../store/downloadsStore';
import { triggerDownloads } from '../utils/triggerDownload';
import { currentFocus } from '../utils/focus';
import type {
  DownloadItem,
  DownloadQuality,
  DownloadRejection,
  RetrievalTier,
  StartDownloadResult,
} from '../types';

export interface DownloadOptions {
  includeMetadata?: boolean;
  archiveName?: string;
  restoreTier?: RetrievalTier;
  /** Segment clips: cut from the viewing copy (default) or the original. */
  quality?: DownloadQuality;
}

export function useDownloadPermissions() {
  const ability = useAbility(AbilityContext) as AppAbility;
  return {
    canDownload: ability.can(Actions.DOWNLOAD, Subjects.ASSET),
    canRestore: ability.can(Actions.RESTORE, Subjects.ASSET),
  };
}

export function useDownloads() {
  const { t } = useI18n('assets');
  const { canDownload, canRestore } = useDownloadPermissions();
  const start = useStartDownload();
  const mint = useMintDownloadUrls();
  const { promptRestore } = useDownloadsActions();
  const { showActivity } = useAssetBinActions();

  const reportRejected = useCallback(
    (rejected: DownloadRejection[]) => {
      if (rejected.length > 0) {
        toast.warning(t('DOWNLOADS.SOME_SKIPPED', { count: rejected.length }), {
          description: rejected
            .slice(0, 3)
            .map((r) => r.reason)
            .join(' · '),
        });
      }
    },
    [t]
  );

  const handleResult = useCallback(
    (
      result: StartDownloadResult,
      items: DownloadItem[],
      options: DownloadOptions,
      returnFocus: HTMLElement | null
    ) => {
      reportRejected(result.rejected ?? []);
      if (result.mode === 'direct') {
        triggerDownloads(result.files);
        return;
      }
      if (result.mode === 'restore_required') {
        if (canRestore) {
          promptRestore({
            kind: 'selection',
            items,
            options,
            restore: result.restore,
            archivedCount: result.archivedCount,
            returnFocus,
          });
        } else {
          toast.warning(t('DOWNLOADS.RESTORE_FORBIDDEN'));
        }
        return;
      }
      const { job } = result;
      if (job.state === 'restore_required') {
        // A job made before restores were confirmed up front.
        if (canRestore) {
          promptRestore({ kind: 'job', job, returnFocus });
        } else {
          toast.warning(t('DOWNLOADS.RESTORE_FORBIDDEN'));
        }
        return;
      }
      if (job.state === 'ready') {
        // A reused zip: the same selection was already built and has not expired.
        void mint
          .mutateAsync(job.jobId)
          .then(triggerDownloads)
          .catch((error: unknown) => {
            const message = ApiError.isApiError(error) ? error.message : t('DOWNLOADS.FAILED');
            toast.error(t('DOWNLOADS.FAILED'), { description: message });
          });
        return;
      }
      toast.info(
        job.state === 'restoring'
          ? t('DOWNLOADS.RESTORE_STARTED_TOAST')
          : job.state === 'rendering'
            ? t('DOWNLOADS.RENDERING_TOAST', { count: job.renderTotal ?? 1 })
            : t('DOWNLOADS.PREPARING'),
        {
          description: t('DOWNLOADS.TRACK_HINT'),
          action: {
            label: t('DOWNLOADS.VIEW_IN_ACTIVITY'),
            onClick: () => showActivity(job.jobId),
          },
        }
      );
    },
    [canRestore, mint, promptRestore, reportRejected, showActivity, t]
  );

  /** Start a download; resolves to the server's answer, or null when it failed. */
  const download = useCallback(
    async (
      items: DownloadItem[],
      options: DownloadOptions = {}
    ): Promise<StartDownloadResult | null> => {
      if (!canDownload || items.length === 0) return null;
      // Captured before the request: the control may re-render or lose focus meanwhile.
      const returnFocus = currentFocus();
      try {
        const result = await start.mutateAsync({ items, ...options });
        handleResult(result, items, options, returnFocus);
        return result;
      } catch (error) {
        const message = ApiError.isApiError(error) ? error.message : t('DOWNLOADS.FAILED');
        toast.error(t('DOWNLOADS.FAILED'), { description: message });
        return null;
      }
    },
    [canDownload, handleResult, start, t]
  );

  /** Mint fresh URLs for a ready job and start them (Activity, the profile history). */
  const deliver = useCallback(
    async (jobId: string) => {
      try {
        const files = await mint.mutateAsync(jobId);
        triggerDownloads(files);
      } catch (error) {
        const message = ApiError.isApiError(error) ? error.message : t('DOWNLOADS.FAILED');
        toast.error(t('DOWNLOADS.FAILED'), { description: message });
      }
    },
    [mint, t]
  );

  return {
    download,
    deliver,
    canDownload,
    canRestore,
    isStarting: start.isPending,
  };
}
