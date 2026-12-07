/**
 * What the Bin panel's Activity side shows, and the running-job count for its badges.
 */

import { useDownloadJobs } from '../api';
import { useDownloadPermissions } from '../hooks/useDownloads';
import { ACTIVE_STATES, type DownloadJob } from '../types';

/** How far back a settled job stays in Activity. */
export const ACTIVITY_WINDOW_MS = 24 * 60 * 60 * 1000;
/** One list query backs Activity and the badges (same key, so one request). */
export const ACTIVITY_FETCH = 50;

/** Jobs Activity shows: active ones, and settled ones from the last day, newest first. */
export function activityJobs(
  jobs: DownloadJob[],
  now: number,
  focus?: DownloadJob | null
): DownloadJob[] {
  const recent = jobs.filter(
    (job) =>
      ACTIVE_STATES.has(job.state) ||
      now - Date.parse(job.updatedAt ?? job.createdAt) <= ACTIVITY_WINDOW_MS
  );
  if (focus && !recent.some((j) => j.jobId === focus.jobId)) recent.unshift(focus);
  return recent;
}

/** A job doing work right now. `restore_required` is active but waiting on the USER (a
 *  restore decision), so it stays listed in Activity without lighting "running". */
export function isRunning(job: Pick<DownloadJob, 'state'>): boolean {
  return ACTIVE_STATES.has(job.state) && job.state !== 'restore_required';
}

/** How many of the user's downloads are running (the Bin button's dot, the tab count). */
export function useActiveDownloadCount(): number {
  const { canDownload } = useDownloadPermissions();
  const { data } = useDownloadJobs(ACTIVITY_FETCH, canDownload);
  return (data?.items ?? []).filter(isRunning).length;
}
