/**
 * Upload progress + completion notifications.
 *
 * Uses the app's shared toast surface (`Toaster` from the design system, mounted
 * once in App.tsx — sonner, top-right, theme-aware) rather than a bespoke
 * floating element. An earlier version hand-rolled a `fixed bottom-4 right-4`
 * pill with its own border/shadow classes, which put upload notifications in a
 * different corner from every other notification in the product and bypassed
 * the shared theming, motion, stacking and screen-reader behaviour.
 *
 * A single toast is kept alive by id for the batch: a persistent loading toast
 * while bytes move (with an action that reopens the modal), swapped to a success
 * toast when the batch finishes. There is no custom markup and no custom
 * positioning — placement and styling come from the shared Toaster.
 */

import { useEffect, useRef } from 'react';
import { toast } from '@/config/design-system';
import { useI18n } from '@/i18n';
import { useUploadManager } from '../contexts/UploadManagerContext';

/** One stable id per batch so progress updates replace rather than stack. */
const TOAST_ID = 'uploads-batch';

export function UploadTray() {
  const { t } = useI18n(['uploads']);
  const { files, totalProgress, isUploading, isModalOpen, openModal, lastResults } =
    useUploadManager();
  // Tracks whether a progress toast is currently open, so completion replaces
  // it instead of leaving a stuck loading toast behind.
  const activeRef = useRef(false);

  useEffect(() => {
    // The modal is its own progress surface; don't double-report.
    if (isModalOpen) {
      if (activeRef.current) {
        toast.dismiss(TOAST_ID);
        activeRef.current = false;
      }
      return;
    }

    if (isUploading) {
      const uploading = files.filter(
        (f) => f.progress?.uploadStarted && !f.progress?.uploadComplete
      ).length;
      toast.loading(
        t('TRAY.UPLOADING', {
          defaultValue: 'Uploading {{count}} file(s)… {{progress}}%',
          count: uploading,
          progress: totalProgress,
        }),
        {
          id: TOAST_ID,
          action: {
            label: t('TRAY.VIEW', { defaultValue: 'View' }),
            onClick: openModal,
          },
          // Determinate task-progress bar driven by the batch's byte progress.
          progress: totalProgress,
        }
      );
      activeRef.current = true;
      return;
    }

    if (lastResults.length > 0 && activeRef.current) {
      toast.success(
        t('TRAY.COMPLETE', {
          defaultValue: '{{count}} upload(s) complete',
          count: lastResults.length,
        }),
        { id: TOAST_ID }
      );
      activeRef.current = false;
    }
  }, [isModalOpen, isUploading, files, totalProgress, lastResults, openModal, t]);

  // Nothing rendered: the shared Toaster owns the surface.
  return null;
}
