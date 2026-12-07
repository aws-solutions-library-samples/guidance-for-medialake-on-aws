/**
 * DownloadsCard — the profile page's download history.
 *
 * The long view: every download the user still has, newest first, a page at a time
 * ("Show more"). Live and recent jobs are on the Bin panel's Activity side, which is
 * where notifications link. A job here keeps its Download button until the zip expires,
 * so a dismissed notification never loses a download.
 *
 * Without `assets:download` the list endpoint answers 403, so the card renders nothing.
 * `focusJobId` (the legacy `/me?download={jobId}` link) is still honoured: that job is
 * shown at the top and ringed.
 */

import { useEffect, useRef } from 'react';
import { motion } from 'framer-motion';
import clsx from 'clsx';
import { Download } from 'lucide-react';
import { Button, Skeleton } from '@/config/design-system';
import { surfaceClasses } from '@/config/surface';
import { useI18n } from '@/i18n';
import { useDownloadHistory, useDownloadJob } from '../api';
import { useDownloadJobActions } from '../hooks/useDownloadJobActions';
import { useDownloadPermissions } from '../hooks/useDownloads';
import { DownloadJobRow } from './DownloadJobRow';
import type { DownloadJob } from '../types';

const PAGE = 25;

export interface DownloadsCardProps {
  /** A job to show and ring (legacy `/me?download={jobId}` links). */
  focusJobId?: string;
}

export function DownloadsCard({ focusJobId: focusId }: DownloadsCardProps = {}) {
  const { t } = useI18n(['assets', 'common']);
  const { canDownload } = useDownloadPermissions();
  const history = useDownloadHistory(PAGE, canDownload);
  const focused = useDownloadJob(canDownload ? focusId : undefined);
  const actions = useDownloadJobActions();
  const cardRef = useRef<HTMLElement>(null);

  const items: DownloadJob[] = history.data?.pages.flatMap((page) => page.items) ?? [];
  const jobs =
    focused.data && !items.some((j) => j.jobId === focused.data?.jobId)
      ? [focused.data, ...items]
      : items;

  const focusShown = Boolean(focusId) && jobs.some((j) => j.jobId === focusId);
  useEffect(() => {
    if (focusShown) cardRef.current?.scrollIntoView({ behavior: 'smooth', block: 'start' });
  }, [focusShown]);

  if (!canDownload) return null;

  return (
    <motion.section
      ref={cardRef}
      id="downloads"
      initial={{ opacity: 0, y: 8 }}
      animate={{ opacity: 1, y: 0 }}
      className={clsx(surfaceClasses('card'), 'p-5')}
      aria-labelledby="profile-downloads-heading"
      data-testid="profile-downloads-card"
    >
      <div className="flex items-center gap-2 mb-3">
        <Download className="w-4 h-4 text-primary" aria-hidden="true" />
        <h2 id="profile-downloads-heading" className="text-base font-semibold text-text">
          {t('DOWNLOADS.PROFILE_TITLE')}
        </h2>
      </div>
      <p className="text-xs text-text-tertiary mb-3">{t('DOWNLOADS.PROFILE_HINT')}</p>

      {history.isLoading ? (
        <div className="space-y-2">
          <Skeleton className="h-10 w-full" />
          <Skeleton className="h-10 w-full" />
        </div>
      ) : history.isError ? (
        <div className="text-sm text-text-secondary">
          {t('DOWNLOADS.LOAD_FAILED')}{' '}
          <Button size="sm" variant="ghost" onPress={() => void history.refetch()}>
            {t('common:ACTIONS.RETRY')}
          </Button>
        </div>
      ) : jobs.length === 0 ? (
        <p className="text-sm text-text-secondary">{t('DOWNLOADS.PROFILE_EMPTY')}</p>
      ) : (
        <>
          <ul className="space-y-1">
            {jobs.map((job) => (
              <DownloadJobRow
                key={job.jobId}
                job={job}
                highlighted={job.jobId === focusId}
                {...actions}
              />
            ))}
          </ul>
          {history.hasNextPage && (
            <div className="mt-2 text-center">
              <Button
                size="sm"
                variant="ghost"
                onPress={() => void history.fetchNextPage()}
                isDisabled={history.isFetchingNextPage}
                data-testid="profile-downloads-more"
              >
                {t('DOWNLOADS.SHOW_MORE')}
              </Button>
            </div>
          )}
        </>
      )}
    </motion.section>
  );
}
