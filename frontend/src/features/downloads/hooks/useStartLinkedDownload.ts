/**
 * Start a ready download from a link (a notification's Download action, or its toast).
 *
 * The URL is minted now, at the click, and the browser download starts where the
 * user is. When the job cannot be downloaded yet or any more (still restoring or
 * zipping: 409; removed or someone else's: 404), Activity opens on it instead, which
 * shows why. Any other failure is reported.
 */

import { useCallback } from 'react';
import { useAssetBinActions } from '@/features/asset-bin/store';
import { ApiError } from '@/shared/api';
import { toast } from '@/shared/toast';
import { useI18n } from '@/i18n';
import { useMintDownloadUrls } from '../api';
import { triggerDownloads } from '../utils/triggerDownload';

export function useStartLinkedDownload() {
  const { t } = useI18n('assets');
  const mint = useMintDownloadUrls();
  const { showActivity } = useAssetBinActions();

  return useCallback(
    async (jobId: string): Promise<'started' | 'shown' | 'failed'> => {
      try {
        triggerDownloads(await mint.mutateAsync(jobId));
        return 'started';
      } catch (error) {
        if (ApiError.isApiError(error) && (error.status === 409 || error.status === 404)) {
          showActivity(jobId);
          return 'shown';
        }
        const message = ApiError.isApiError(error) ? error.message : t('DOWNLOADS.FAILED');
        toast.error(t('DOWNLOADS.FAILED'), { description: message });
        return 'failed';
      }
    },
    [mint, showActivity, t]
  );
}
