/**
 * Upload Button component
 * Requirements: 2.1
 *
 * Features:
 * - Show file count and upload action
 * - Display progress during upload
 * - Disable when no files, while uploading, and once every file has landed
 */

import clsx from 'clsx';
import { useI18n } from '@/i18n';

interface UploadButtonProps {
  onClick: () => void;
  disabled?: boolean;
  isUploading?: boolean;
  progress?: number;
  fileCount?: number;
  /** Every staged file has finished. A second press would send nothing, so the
   *  button says so and stops looking actionable. */
  isComplete?: boolean;
  className?: string;
}

export function UploadButton({
  onClick,
  disabled,
  isUploading,
  progress = 0,
  fileCount = 0,
  isComplete = false,
  className,
}: UploadButtonProps) {
  const { t } = useI18n('uploads');
  const state = isUploading ? 'uploading' : isComplete ? 'complete' : 'idle';
  const inactive = disabled || fileCount === 0 || isComplete;

  return (
    <button
      type="button"
      onClick={onClick}
      disabled={inactive}
      data-uppy-element="upload-button"
      data-state={state}
      className={clsx(
        'relative px-6 py-2.5 rounded-lg font-medium transition-all duration-200',
        'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-offset-2',
        isUploading && 'bg-primary text-text-on-primary cursor-wait',
        !isUploading &&
          !inactive &&
          'bg-primary text-text-on-primary hover:bg-primary/90 focus-visible:ring-primary',
        !isUploading && inactive && 'bg-surface text-text-secondary cursor-not-allowed',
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
          ? t('ACTIONS.UPLOADING_PERCENT', { progress })
          : isComplete
            ? t('ACTIONS.UPLOADED')
            : t('ACTIONS.UPLOAD_FILES', { count: fileCount })}
      </span>
    </button>
  );
}
