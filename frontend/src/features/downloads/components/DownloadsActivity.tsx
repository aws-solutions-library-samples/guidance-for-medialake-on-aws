/**
 * DownloadsActivity — the Bin panel's Activity side: the downloads the user started.
 *
 * Short-term and live, by design: everything still running, plus anything that settled
 * in the last day. The profile page keeps the full history (`/me`, "View all"). The bell
 * says when a job finishes; this is where its state and its Download button live.
 *
 * Jobs come from the server (`GET downloads`), so they follow the user across tabs and
 * reloads. The list polls only while a job is active. A notification link or a toast's
 * "View in Activity" rings one job (`focusJobId`) and scrolls to it; that job is shown
 * even when it is older than the window.
 *
 * Built as one source of rows so other job kinds (pipeline runs) can join the same list.
 */

import { useEffect, useMemo, useRef } from 'react';
import { Link } from '@tanstack/react-router';
import { Activity as ActivityIcon } from 'lucide-react';
import { Button, Skeleton } from '@/config/design-system';
import { useI18n } from '@/i18n';
import { useDownloadJob, useDownloadJobs } from '../api';
import { useDownloadJobActions } from '../hooks/useDownloadJobActions';
import { useDownloadPermissions } from '../hooks/useDownloads';
import { DownloadJobRow } from './DownloadJobRow';
import { ACTIVITY_FETCH, activityJobs } from '../utils/activity';

export interface DownloadsActivityProps {
  focusJobId?: string | null;
  /** Called when the user follows the "full history" link (the panel closes). */
  onNavigateAway?: () => void;
  /** Injectable clock for tests. */
  now?: () => number;
}

export function DownloadsActivity({
  focusJobId,
  onNavigateAway,
  now = Date.now,
}: DownloadsActivityProps) {
  const { t } = useI18n(['assets', 'common']);
  const { canDownload } = useDownloadPermissions();
  const { data, isLoading, isError, refetch } = useDownloadJobs(ACTIVITY_FETCH, canDownload);
  const focused = useDownloadJob(canDownload ? focusJobId : undefined);
  const actions = useDownloadJobActions();
  const focusRef = useRef<HTMLDivElement>(null);

  const jobs = useMemo(
    () => activityJobs(data?.items ?? [], now(), focused.data),
    [data, focused.data, now]
  );
  const focusShown = Boolean(focusJobId) && jobs.some((j) => j.jobId === focusJobId);
  useEffect(() => {
    if (!focusShown) return;
    const row = focusRef.current?.querySelector(`[data-testid="download-job-${focusJobId}"]`);
    row?.scrollIntoView({ behavior: 'smooth', block: 'center' });
  }, [focusShown, focusJobId]);

  if (!canDownload) {
    return (
      <p className="py-8 text-center text-sm text-text-secondary" data-testid="activity-forbidden">
        {t('DOWNLOADS.NO_PERMISSION')}
      </p>
    );
  }

  return (
    <div ref={focusRef} className="space-y-3" data-testid="activity-view">
      {isLoading ? (
        <div className="space-y-2">
          <Skeleton className="h-10 w-full" />
          <Skeleton className="h-10 w-full" />
        </div>
      ) : isError ? (
        <div className="text-sm text-text-secondary">
          {t('DOWNLOADS.LOAD_FAILED')}{' '}
          <Button size="sm" variant="ghost" onPress={() => void refetch()}>
            {t('common:ACTIONS.RETRY')}
          </Button>
        </div>
      ) : jobs.length === 0 ? (
        <div className="py-12 text-center text-text-secondary" data-testid="activity-empty">
          <ActivityIcon className="mx-auto mb-3 h-10 w-10 opacity-50" aria-hidden="true" />
          <h4 className="mb-1 text-base font-medium">{t('ACTIVITY.EMPTY_TITLE')}</h4>
          <p className="mx-auto max-w-[260px] text-sm opacity-70">{t('ACTIVITY.EMPTY_BODY')}</p>
        </div>
      ) : (
        <>
          <h4 className="text-xs font-semibold uppercase tracking-wide text-text-tertiary">
            {t('ACTIVITY.DOWNLOADS')}
          </h4>
          <ul className="space-y-1">
            {jobs.map((job) => (
              <DownloadJobRow
                key={job.jobId}
                job={job}
                highlighted={job.jobId === focusJobId}
                {...actions}
              />
            ))}
          </ul>
        </>
      )}
      <div className="pt-1 text-center">
        <Link
          to="/me"
          hash="downloads"
          onClick={onNavigateAway}
          className="text-xs text-primary hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary rounded"
          data-testid="activity-full-history"
        >
          {t('ACTIVITY.FULL_HISTORY')}
        </Link>
      </div>
    </div>
  );
}
