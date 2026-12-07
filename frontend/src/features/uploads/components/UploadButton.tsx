/**
 * Upload Button component
 * Requirements: 2.1
 *
 * Features:
 * - Show file count and upload action
 * - Display progress during upload
 * - Disable when no files or uploading
 */

import clsx from 'clsx';

interface UploadButtonProps {
  onClick: () => void;
  disabled?: boolean;
  isUploading?: boolean;
  progress?: number;
  fileCount?: number;
  className?: string;
}

export function UploadButton({
  onClick,
  disabled,
  isUploading,
  progress = 0,
  fileCount = 0,
  className,
}: UploadButtonProps) {
  const state = isUploading ? 'uploading' : 'idle';

  return (
    <button
      type="button"
      onClick={onClick}
      disabled={disabled || fileCount === 0}
      data-uppy-element="upload-button"
      data-state={state}
      className={clsx(
        'relative px-6 py-2.5 rounded-lg font-medium transition-all duration-200',
        'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-offset-2',
        isUploading && 'bg-primary text-text-on-primary cursor-wait',
        !isUploading &&
          !disabled &&
          fileCount > 0 &&
          'bg-primary text-text-on-primary hover:bg-primary/90 focus-visible:ring-primary',
        (disabled || fileCount === 0) && 'bg-surface text-text-secondary cursor-not-allowed',
        className
      )}
    >
      {/* Progress background */}
      {isUploading && (
        <div
          className="absolute inset-0 bg-primary/80 rounded-lg transition-all duration-300"
          style={{ width: `${progress}%` }}
        />
      )}
      <span className="relative z-10">
        {isUploading
          ? `Uploading ${progress}%`
          : `Upload ${fileCount} file${fileCount !== 1 ? 's' : ''}`}
      </span>
    </button>
  );
}
