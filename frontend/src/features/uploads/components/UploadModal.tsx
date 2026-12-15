/**
 * Upload Modal component
 * Requirements: 1.1, 2.1, 2.2, 2.3, 2.4, 3.1, 3.2, 6.1, 6.2
 *
 * Features:
 * - Dialog with UploadDropzone, UploadFileList, and UploadButton
 * - useAssetUpload hook for upload functionality
 * - Cancel all and close actions
 */

import { useEffect, useRef } from 'react';
import { UppyContextProvider } from '@uppy/react';
import { useI18n } from '@/i18n';
import { Dialog, Button } from '@/config/design-system';
import { UploadDropzone } from './UploadDropzone';
import { UploadDestinationPicker } from './UploadDestinationPicker';
import { UploadFileList } from './UploadFileList';
import { UploadButton } from './UploadButton';
import { useUploadManager } from '../contexts/UploadManagerContext';
import { ASSET_UPLOAD_CONFIG } from '../config/upload-configs';

interface UploadModalProps {
  isOpen: boolean;
  onClose: () => void;
}

export function UploadModal({ isOpen, onClose }: UploadModalProps) {
  const { t } = useI18n(['uploads', 'common']);
  // The upload engine + destination live in the app-wide manager (one Uppy
  // instance at the layout root), so closing this modal never interrupts an
  // in-flight batch — the UploadTray takes over as the progress surface.
  const {
    uppy,
    files,
    totalProgress,
    isUploading,
    upload,
    cancelAll,
    removeFile,
    destination,
    setDestination,
  } = useUploadManager();

  // When the upload starts, every other control in the dialog becomes disabled
  // and the browser drops focus to <body>; move it to the Close control so the
  // keyboard (Escape, Enter) still works.
  const closeButtonRef = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    if (isOpen && isUploading) closeButtonRef.current?.focus();
  }, [isOpen, isUploading]);

  // Every staged file landed (none failed): the batch is done, and pressing Upload
  // again would send nothing, so the button must not still look like the next step.
  const allComplete =
    files.length > 0 && files.every((f) => f.progress?.uploadComplete && !f.error);

  const handleClose = () => {
    // Closing during an upload no longer cancels it: the batch keeps running on
    // the app-wide manager and the UploadTray becomes the progress surface
    // ("click away"). An idle close still clears the staged queue.
    if (!isUploading && files.length > 0) {
      cancelAll();
    }
    onClose();
  };

  const handleUpload = async () => {
    await upload();
  };

  const formatFileSize = (bytes: number): string => {
    if (bytes === 0) return '0 B';
    const k = 1024;
    const sizes = ['B', 'KB', 'MB', 'GB'];
    const i = Math.floor(Math.log(bytes) / Math.log(k));
    return `${parseFloat((bytes / Math.pow(k, i)).toFixed(1))} ${sizes[i]}`;
  };

  const note = `Supported: images, audio, video • Max ${ASSET_UPLOAD_CONFIG.maxFiles} files • Up to ${formatFileSize(ASSET_UPLOAD_CONFIG.maxFileSize)} each`;

  return (
    <Dialog isOpen={isOpen} onClose={handleClose} size="lg">
      <UppyContextProvider uppy={uppy}>
        <div className="flex flex-col gap-1 mb-4">
          <h2 className="text-xl font-semibold text-text">{t('MODAL.TITLE')}</h2>
          <p className="text-sm font-normal text-text-secondary">{t('MODAL.SUBTITLE')}</p>
        </div>

        <div className="space-y-4">
          {/* Destination (granted connector/alias targets + recents/favorites;
              hidden entirely when the caller has only the managed library) */}
          <UploadDestinationPicker
            value={destination}
            onChange={setDestination}
            disabled={isUploading}
          />

          {/* Dropzone */}
          <UploadDropzone note={note} disabled={isUploading} />

          {/* File List */}
          {files.length > 0 && (
            <div className="max-h-64 overflow-y-auto">
              <UploadFileList files={files} onRemove={removeFile} disabled={isUploading} />
            </div>
          )}
        </div>

        <div className="flex justify-between pt-6">
          <div className="flex gap-2">
            {files.length > 0 && !isUploading && (
              <Button
                variant="ghost"
                onPress={cancelAll}
                className="text-text-secondary hover:text-text"
              >
                {t('ACTIONS.CLEAR_ALL')}
              </Button>
            )}
          </div>
          <div className="flex gap-2">
            {/* Stays enabled mid-upload: closing then is a non-cancelling "click away"
                (the tray takes over), and it is the dialog's one focusable control
                while everything else is disabled — without it focus falls to <body>
                and Escape never reaches the overlay. */}
            <Button
              ref={closeButtonRef}
              variant="ghost"
              onPress={handleClose}
              className="text-text-secondary hover:text-text"
            >
              {isUploading ? t('MODAL.CLOSE') : t('ACTIONS.CANCEL')}
            </Button>
            <UploadButton
              onClick={handleUpload}
              // A destination is REQUIRED (the managed Media Library default is
              // gated until its own phase), so uploading without one would
              // presign against nothing.
              disabled={isUploading || !destination.target}
              isUploading={isUploading}
              progress={totalProgress}
              fileCount={files.length}
              isComplete={allComplete}
            />
          </div>
        </div>
      </UppyContextProvider>
    </Dialog>
  );
}
