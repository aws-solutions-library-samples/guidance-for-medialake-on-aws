/**
 * Refresh download state the moment a download notification arrives.
 *
 * The notification transport already re-dispatches job lifecycle notifications as a
 * `workflow-notification` CustomEvent; a download's carries `metadata.kind ===
 * 'download'` and its `jobId`. Invalidating here makes the tray and the profile card
 * react at once instead of on their next poll. The bell itself is unchanged — the
 * notification links to `/me?download={jobId}`.
 */

import { useEffect } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { invalidateDownloads } from '../api';

interface DownloadNotification {
  metadata?: { kind?: string; jobId?: string; job_id?: string };
}

export function downloadJobIdOf(notification: unknown): string | null {
  const metadata = (notification as DownloadNotification | null)?.metadata;
  if (!metadata || metadata.kind !== 'download') return null;
  return metadata.jobId ?? metadata.job_id ?? null;
}

export function useDownloadNotifications(): void {
  const queryClient = useQueryClient();
  useEffect(() => {
    const onNotification = (event: Event) => {
      const jobId = downloadJobIdOf((event as CustomEvent).detail);
      if (jobId) invalidateDownloads(queryClient, jobId);
    };
    window.addEventListener('workflow-notification', onNotification);
    return () => window.removeEventListener('workflow-notification', onNotification);
  }, [queryClient]);
}
