/**
 * Download links → the Bin panel's Activity side.
 *
 * Download notifications link to `?activity={jobId}`, a query parameter that works on
 * any page. Two paths reach it:
 *
 * * **Clicking a notification** (bell or toast): `activityJobFromUrl` recognises the
 *   link and the caller opens Activity in place, so the user stays on their page.
 * * **Opening the link cold** (a new tab, an email, a reload): `useActivityDeepLink`
 *   sees the parameter on load, opens Activity on that job, and removes the parameter
 *   so a reload does not reopen it.
 *
 * A ready download's notification also carries a Download action, `?download={jobId}`.
 * Clicking it starts the download where the user is (`downloadJobFromUrl` recognises it;
 * see `useStartLinkedDownload`). Opened cold, it opens Activity on the job: a download
 * should start from a click, not from loading a page.
 *
 * Links sent before Activity existed point at `/me?download={jobId}`. Clicked in the
 * app they start the download too; opened cold they still land on the profile page,
 * whose history card rings the job.
 */

import { useEffect } from 'react';
import { useNavigate, useRouterState } from '@tanstack/react-router';
import { useAssetBinActions } from '@/features/asset-bin/store';

export const ACTIVITY_PARAM = 'activity';
export const DOWNLOAD_PARAM = 'download';

/** The job an in-app URL points Activity at, or null when it is not an Activity link. */
export function activityJobFromUrl(url: string): string | null {
  try {
    const parsed = new URL(url, 'https://app.local');
    const jobId = parsed.searchParams.get(ACTIVITY_PARAM);
    return jobId ? jobId : null;
  } catch {
    return null;
  }
}

/** The ready job an in-app URL asks to download now (`?download=`, any page), or null. */
export function downloadJobFromUrl(url: string): string | null {
  try {
    const jobId = new URL(url, 'https://app.local').searchParams.get(DOWNLOAD_PARAM);
    return jobId ? jobId : null;
  } catch {
    return null;
  }
}

/** Open Activity for `?activity=` (or a cold `?download=`) on load, then drop it. */
export function useActivityDeepLink(): void {
  const navigate = useNavigate();
  const search = useRouterState({ select: (state) => state.location.searchStr });
  const pathname = useRouterState({ select: (state) => state.location.pathname });
  const { showActivity } = useAssetBinActions();

  useEffect(() => {
    const params = new URLSearchParams(search);
    // `/me?download=` is the profile page's own (older) deep link; leave it to the page.
    const param = params.get(ACTIVITY_PARAM)
      ? ACTIVITY_PARAM
      : params.get(DOWNLOAD_PARAM) && pathname !== '/me'
        ? DOWNLOAD_PARAM
        : null;
    const jobId = param ? params.get(param) : null;
    if (!param || !jobId) return;
    showActivity(jobId);
    void navigate({
      to: '.',
      search: (prev: Record<string, unknown>) => {
        const rest = { ...prev };
        delete rest[param];
        return rest;
      },
      replace: true,
    });
  }, [search, pathname, navigate, showActivity]);
}
