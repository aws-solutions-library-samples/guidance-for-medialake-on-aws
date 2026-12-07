/**
 * Downloads feature — presigned single-file downloads, zip jobs, restores.
 *
 * Every surface calls `useDownloads().download(items)`; the app layout mounts
 * `<DownloadsHost />` once; the Bin panel's Activity side shows `<DownloadsActivity />`
 * (live and recent jobs); the profile page shows `<DownloadsCard />` (the full history).
 */

export { useDownloads, useDownloadPermissions } from './hooks/useDownloads';
export type { DownloadOptions } from './hooks/useDownloads';
export { DownloadsHost } from './components/DownloadsHost';
export { DownloadsCard } from './components/DownloadsCard';
export { DownloadsActivity } from './components/DownloadsActivity';
export { useActiveDownloadCount } from './utils/activity';
export { downloadKeys } from './api';
export {
  ACTIVITY_PARAM,
  activityJobFromUrl,
  useActivityDeepLink,
} from './hooks/useActivityDeepLink';
export type {
  DownloadItem,
  DownloadJob,
  DownloadJobState,
  DownloadQuality,
  RetrievalTier,
} from './types';
