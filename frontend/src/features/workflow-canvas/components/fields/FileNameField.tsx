/**
 * FileNameField — a file picker that stores the chosen file's NAME.
 *
 * A node config is a document: the upload path belongs to the asset surfaces,
 * not to a pipeline definition, so this records what the author picked rather
 * than its contents.
 *
 * `maxSizeMb` is enforced here. It used to be read off the descriptor and then
 * ignored, which is worse than not declaring it: an author picking an oversized
 * file got a config that looked accepted. An over-limit pick is rejected with a
 * visible reason and the input is cleared, so nothing half-selected is left
 * behind.
 */

import { useId, useState } from 'react';
import { Label } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';

const BYTES_PER_MB = 1024 * 1024;

interface FileNameFieldProps {
  label: string;
  /** Already-translated description text, if the descriptor carries one. */
  description?: string;
  value: unknown;
  onChange: (fileName: string) => void;
  required?: boolean;
  disabled?: boolean;
  /** `accept` attribute from the field descriptor. */
  accept?: string | null;
  /** Size ceiling from the field descriptor, in megabytes. */
  maxSizeMb?: number | null;
  /** Form-level validation error for this field. */
  error?: string;
  showError?: boolean;
  labelId?: string;
  descriptionId?: string;
  errorId?: string;
  ariaDescribedBy?: string;
}

export function FileNameField({
  label,
  description,
  value,
  onChange,
  required,
  disabled,
  accept,
  maxSizeMb,
  error,
  showError,
  labelId,
  descriptionId,
  errorId,
  ariaDescribedBy,
}: FileNameFieldProps) {
  const { t } = useI18n('workflows');
  const [sizeError, setSizeError] = useState<string | null>(null);
  const fallbackErrorId = useId();

  const message = sizeError ?? (showError ? error : undefined);
  // The message must be REACHABLE from the input, not merely rendered near it.
  // `errorId` is only supplied for form-level errors, so a locally-raised size
  // rejection needs an id of its own — otherwise the one message a screen-reader
  // user needs is the one they never hear.
  const messageId = errorId ?? fallbackErrorId;
  const describedBy =
    [ariaDescribedBy, message ? messageId : null].filter(Boolean).join(' ') || undefined;

  return (
    <div className="flex flex-col gap-1">
      <Label id={labelId} className="text-sm font-medium text-[var(--color-text)]">
        {label}
        {required && <span className="text-danger ml-1">*</span>}
      </Label>
      <input
        type="file"
        aria-labelledby={labelId}
        aria-describedby={describedBy}
        aria-invalid={message ? true : undefined}
        accept={accept ?? undefined}
        disabled={disabled}
        onChange={(event) => {
          const picked = event.target.files?.[0];
          if (!picked) return;
          if (typeof maxSizeMb === 'number' && picked.size > maxSizeMb * BYTES_PER_MB) {
            event.target.value = '';
            setSizeError(t('FORM.FILE_TOO_LARGE', { maxSizeMb }));
            return;
          }
          setSizeError(null);
          onChange(picked.name);
        }}
        className="block w-full text-sm text-[var(--color-text-secondary)] file:mr-3 file:rounded-lg file:border-0 file:bg-[var(--surface-bg-hover)] file:px-3 file:py-1.5 file:text-sm file:text-[var(--color-text)]"
      />
      {typeof value === 'string' && value !== '' && (
        <p className="text-xs text-[var(--color-text)]">{value}</p>
      )}
      {description && (
        <p id={descriptionId} className="text-xs text-[var(--color-text-secondary)]">
          {description}
        </p>
      )}
      {message && (
        <p id={messageId} className="text-xs text-danger">
          {message}
        </p>
      )}
    </div>
  );
}
