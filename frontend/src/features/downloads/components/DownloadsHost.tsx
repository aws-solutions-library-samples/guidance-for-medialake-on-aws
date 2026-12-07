/**
 * Mounted once in the app layout: the restore dialog, the listener that refreshes
 * download state when a download notification arrives, and the `?activity=` deep link. Wrapped in an error
 * boundary so a downloads failure never takes the page with it.
 */

import { FeatureErrorBoundary } from '@/shared/components/errors';
import { useActivityDeepLink } from '../hooks/useActivityDeepLink';
import { useDownloadNotifications } from '../hooks/useDownloadNotifications';
import { RestoreConfirmDialog } from './RestoreConfirmDialog';

function DownloadsHostInner() {
  useDownloadNotifications();
  useActivityDeepLink();
  return (
    <>
      <RestoreConfirmDialog />
    </>
  );
}

export function DownloadsHost() {
  return (
    <FeatureErrorBoundary feature="downloads" fallback={null}>
      <DownloadsHostInner />
    </FeatureErrorBoundary>
  );
}
