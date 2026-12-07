/**
 * Upload File List component
 * Requirements: 2.3, 2.4, 6.2
 *
 * Features:
 * - Display file name, size, progress, status
 * - Show error messages for failed uploads
 * - Remove button with aria-label containing file name
 */

import type { UppyFile, Meta, Body } from '@uppy/core';
import clsx from 'clsx';

interface UploadFileListProps {
  files: UppyFile<Meta, Body>[];
  onRemove?: (fileId: string) => void;
  disabled?: boolean;
}

export function UploadFileList({ files, onRemove, disabled }: UploadFileListProps) {
  if (files.length === 0) return null;

  return (
    <ul className="space-y-2" data-uppy-element="file-list">
      {files.map((file) => {
        const progress = file.progress?.percentage ?? 0;
        const isUploading = file.progress?.uploadStarted && !file.progress?.uploadComplete;
        const isComplete = file.progress?.uploadComplete;
        const hasError = !!file.error;

        return (
          <li
            key={file.id}
            data-uppy-element="file-item"
            data-status={
              hasError ? 'error' : isComplete ? 'complete' : isUploading ? 'uploading' : 'pending'
            }
            className={clsx(
              'flex items-center gap-3 p-3 rounded-lg border',
              hasError && 'border-status-error-text/30 bg-status-error-bg',
              isComplete && 'border-status-success-text/30 bg-status-success-bg',
              !hasError && !isComplete && 'border-border bg-surface'
            )}
          >
            {/* File icon/thumbnail */}
            <div className="w-10 h-10 rounded bg-surface flex items-center justify-center flex-shrink-0">
              {file.preview ? (
                <img src={file.preview} alt="" className="w-full h-full object-cover rounded" />
              ) : (
                <svg
                  className="w-5 h-5 text-text-secondary"
                  fill="none"
                  viewBox="0 0 24 24"
                  stroke="currentColor"
                >
                  <path
                    strokeLinecap="round"
                    strokeLinejoin="round"
                    strokeWidth={2}
                    d="M7 21h10a2 2 0 002-2V9.414a1 1 0 00-.293-.707l-5.414-5.414A1 1 0 0012.586 3H7a2 2 0 00-2 2v14a2 2 0 002 2z"
                  />
                </svg>
              )}
            </div>

            {/* File info */}
            <div className="flex-1 min-w-0">
              <p className="text-sm font-medium text-text truncate">{file.name}</p>
              <p className="text-xs text-text-secondary">
                {formatFileSize(file.size ?? 0)}
                {isUploading && ` • ${progress}%`}
              </p>
              {hasError && <p className="text-xs text-status-error-text mt-1">{file.error}</p>}
            </div>

            {/* Progress bar (uploading) */}
            {isUploading && (
              <div className="w-24 h-1.5 bg-surface rounded-full overflow-hidden">
                <div
                  className="h-full bg-primary transition-all duration-300"
                  style={{ width: `${progress}%` }}
                />
              </div>
            )}

            {/* Status icon */}
            {isComplete && (
              <svg
                className="w-5 h-5 text-status-success-text"
                fill="none"
                viewBox="0 0 24 24"
                stroke="currentColor"
              >
                <path
                  strokeLinecap="round"
                  strokeLinejoin="round"
                  strokeWidth={2}
                  d="M5 13l4 4L19 7"
                />
              </svg>
            )}

            {/* Remove button */}
            {!isUploading && onRemove && !disabled && (
              <button
                type="button"
                onClick={() => onRemove(file.id)}
                className="p-1 text-text-secondary hover:text-text rounded focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary"
                aria-label={`Remove ${file.name}`}
              >
                <svg className="w-4 h-4" fill="none" viewBox="0 0 24 24" stroke="currentColor">
                  <path
                    strokeLinecap="round"
                    strokeLinejoin="round"
                    strokeWidth={2}
                    d="M6 18L18 6M6 6l12 12"
                  />
                </svg>
              </button>
            )}
          </li>
        );
      })}
    </ul>
  );
}

function formatFileSize(bytes: number): string {
  if (bytes === 0) return '0 B';
  const k = 1024;
  const sizes = ['B', 'KB', 'MB', 'GB'];
  const i = Math.floor(Math.log(bytes) / Math.log(k));
  return `${parseFloat((bytes / Math.pow(k, i)).toFixed(1))} ${sizes[i]}`;
}
