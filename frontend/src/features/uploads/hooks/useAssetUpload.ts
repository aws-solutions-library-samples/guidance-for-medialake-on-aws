/**
 * Asset upload hook using Uppy
 * Requirements: 1.1, 1.4, 1.5, 2.1, 2.2, 3.1, 3.2
 *
 * Provides:
 * - files: list of files in the upload queue
 * - totalProgress: aggregate progress percentage
 * - isUploading: whether any files are currently uploading
 * - upload: start uploading all files
 * - cancelAll: cancel all uploads and clear queue
 * - removeFile: remove a specific file from queue
 */

import { useCallback } from 'react';
import { useUppyState } from '@uppy/react';
import { useUppyInstance } from './useUppyInstance';
import { ASSET_UPLOAD_CONFIG } from '../config/upload-configs';
import type { UploadDestination, UploadResult } from '../config/types';

interface UploadCompleteResult {
  successful?: Array<{
    name: string;
    size: number;
    type: string;
    response?: {
      body?: {
        uploadId?: string;
        s3Key?: string;
      };
    };
  }>;
}

interface UseAssetUploadOptions {
  /** Where the bytes go; undefined = the managed media library. */
  destination?: UploadDestination;
  onSuccess?: (results: UploadResult[]) => void;
  onError?: (error: Error) => void;
}

export function useAssetUpload(options: UseAssetUploadOptions = {}) {
  const uppy = useUppyInstance({
    config: ASSET_UPLOAD_CONFIG,
    destination: options.destination,
    onComplete: (result: unknown) => {
      const typedResult = result as UploadCompleteResult;
      const successful =
        typedResult.successful?.map((file) => ({
          uploadId: file.response?.body?.uploadId ?? '',
          s3Key: file.response?.body?.s3Key ?? '',
          fileName: file.name,
          fileSize: file.size,
          fileType: file.type,
        })) ?? [];
      options.onSuccess?.(successful);
    },
    onError: options.onError,
  });

  const files = useUppyState(uppy, (state) => state.files);
  const totalProgress = useUppyState(uppy, (state) => state.totalProgress);
  const isUploading = useUppyState(uppy, (state) =>
    Object.values(state.files).some((f) => f.progress?.uploadStarted && !f.progress?.uploadComplete)
  );

  const upload = useCallback(() => {
    return uppy.upload();
  }, [uppy]);

  const cancelAll = useCallback(() => {
    uppy.cancelAll();
  }, [uppy]);

  const removeFile = useCallback(
    (fileId: string) => {
      uppy.removeFile(fileId);
    },
    [uppy]
  );

  return {
    uppy,
    files: Object.values(files),
    totalProgress,
    isUploading,
    upload,
    cancelAll,
    removeFile,
  };
}
