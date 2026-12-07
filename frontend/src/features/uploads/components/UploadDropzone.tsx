/**
 * Upload Dropzone component
 * Requirements: 6.1
 *
 * Features:
 * - Drag-and-drop support using Uppy's useDropzone hook
 * - Click to browse files
 * - Data attributes for styling (data-drag-active, data-disabled)
 * - Keyboard navigation support (tabIndex)
 */

import { useState, useCallback } from 'react';
import { useDropzone } from '@uppy/react';
import clsx from 'clsx';
import { useI18n } from '@/i18n';

interface UploadDropzoneProps {
  note?: string;
  disabled?: boolean;
  className?: string;
}

export function UploadDropzone({ note, disabled, className }: UploadDropzoneProps) {
  const { t } = useI18n(['uploads', 'common']);
  const [isDragActive, setIsDragActive] = useState(false);

  const handleDragEnter = useCallback(() => setIsDragActive(true), []);
  const handleDragLeave = useCallback(() => setIsDragActive(false), []);
  const handleDrop = useCallback(() => setIsDragActive(false), []);

  const { getRootProps, getInputProps } = useDropzone({
    noClick: disabled,
    onDragEnter: handleDragEnter,
    onDragLeave: handleDragLeave,
    onDrop: handleDrop,
  });

  return (
    <div
      {...getRootProps()}
      data-uppy-element="dropzone"
      data-drag-active={isDragActive}
      data-disabled={disabled}
      role="button"
      aria-label={t('ACCESSIBILITY.UPLOAD_FILES')}
      aria-describedby={note ? 'dropzone-note' : undefined}
      className={clsx(
        'relative border-2 border-dashed rounded-lg p-8 transition-all duration-200',
        'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary focus-visible:ring-offset-2',
        isDragActive && 'border-primary bg-primary/10',
        !isDragActive && !disabled && 'border-border hover:border-primary/50 hover:bg-surface',
        disabled && 'border-border bg-surface cursor-not-allowed opacity-60',
        className
      )}
      tabIndex={disabled ? -1 : 0}
    >
      {/* The drop zone itself is the control; the native input only receives the picked
          files. Uppy hides it with its own stylesheet class, which this app does not
          load, so it rendered as an unstyled "Choose Files" control over the zone. */}
      <input
        {...getInputProps()}
        disabled={disabled}
        aria-hidden="true"
        tabIndex={-1}
        className="sr-only"
        data-testid="upload-dropzone-input"
      />
      <div className="flex flex-col items-center justify-center text-center">
        <svg
          className={clsx('w-12 h-12 mb-4', isDragActive ? 'text-primary' : 'text-text-secondary')}
          fill="none"
          viewBox="0 0 24 24"
          stroke="currentColor"
          aria-hidden="true"
        >
          <path
            strokeLinecap="round"
            strokeLinejoin="round"
            strokeWidth={1.5}
            d="M7 16a4 4 0 01-.88-7.903A5 5 0 1115.9 6L16 6a5 5 0 011 9.9M15 13l-3-3m0 0l-3 3m3-3v12"
          />
        </svg>
        <p className="text-text font-medium">
          {isDragActive ? t('DROPZONE.DROP_HERE') : t('DROPZONE.DRAG_DROP')}
        </p>
        <p className="text-sm text-text-secondary mt-1">{t('DROPZONE.OR_CLICK')}</p>
        {note && (
          <p id="dropzone-note" className="text-xs text-text-secondary mt-3">
            {note}
          </p>
        )}
      </div>
    </div>
  );
}
