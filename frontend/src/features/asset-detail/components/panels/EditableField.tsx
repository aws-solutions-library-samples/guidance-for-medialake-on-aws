/**
 * EditableField Component
 *
 * An inline-editable field for metadata editing.
 * Supports text, dropdown, and date picker input types.
 *
 * @requirements 11.1, 11.2, 11.3, 11.4, 11.5, 11.6
 */

import { useState, useCallback, useRef, useEffect } from 'react';
import { clsx } from 'clsx';
import { useI18n } from '@/i18n';
import { Pencil, Lock, Check, X, Loader2 } from 'lucide-react';

export type EditableFieldInputType = 'text' | 'textarea' | 'dropdown' | 'date';

export interface EditableFieldOption {
  value: string;
  label: string;
}

export interface EditableFieldProps {
  /** Field label */
  label: string;
  /** Current field value */
  value: string;
  /** Whether the field is editable */
  isEditable: boolean;
  /** Input type for editing */
  inputType?: EditableFieldInputType;
  /** Options for dropdown type */
  options?: EditableFieldOption[];
  /** Callback when value is saved */
  onSave: (value: string) => Promise<void> | void;
  /** Optional validation function */
  validate?: (value: string) => string | null;
  /** Placeholder text */
  placeholder?: string;
  /** Optional className for additional styling */
  className?: string;
}

export function EditableField({
  label,
  value,
  isEditable,
  inputType = 'text',
  options = [],
  onSave,
  validate,
  placeholder = '(Not set)',
  className,
}: EditableFieldProps) {
  const { t } = useI18n(['assets', 'common']);
  const [isEditing, setIsEditing] = useState(false);
  const [editValue, setEditValue] = useState(value);
  const [error, setError] = useState<string | null>(null);
  const [isSaving, setIsSaving] = useState(false);
  const [showSuccess, setShowSuccess] = useState(false);
  const rootRef = useRef<HTMLDivElement>(null);
  const inputRef = useRef<HTMLInputElement | HTMLTextAreaElement | HTMLSelectElement>(null);
  const blurSaveTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const successTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  const cancelPendingBlurSave = useCallback(() => {
    if (blurSaveTimerRef.current) {
      clearTimeout(blurSaveTimerRef.current);
      blurSaveTimerRef.current = null;
    }
  }, []);

  useEffect(
    () => () => {
      cancelPendingBlurSave();
      if (successTimerRef.current) clearTimeout(successTimerRef.current);
    },
    [cancelPendingBlurSave]
  );

  // Update edit value when prop value changes
  const [syncedFrom, setSyncedFrom] = useState({ value, isEditing });
  if (syncedFrom.value !== value || syncedFrom.isEditing !== isEditing) {
    setSyncedFrom({ value, isEditing });
    if (!isEditing) setEditValue(value);
  }

  // Focus input when entering edit mode
  useEffect(() => {
    if (isEditing && inputRef.current) {
      inputRef.current.focus();
      if (
        inputRef.current instanceof HTMLInputElement ||
        inputRef.current instanceof HTMLTextAreaElement
      ) {
        inputRef.current.select();
      }
    }
  }, [isEditing]);

  const handleStartEdit = useCallback(() => {
    if (!isEditable) return;
    cancelPendingBlurSave();
    setIsEditing(true);
    setEditValue(value);
    setError(null);
  }, [isEditable, value, cancelPendingBlurSave]);

  const handleCancel = useCallback(() => {
    cancelPendingBlurSave();
    setIsEditing(false);
    setEditValue(value);
    setError(null);
  }, [value, cancelPendingBlurSave]);

  const handleSave = useCallback(async () => {
    cancelPendingBlurSave();
    if (validate) {
      const validationError = validate(editValue);
      if (validationError) {
        setError(validationError);
        return;
      }
    }

    // Don't save if value hasn't changed
    if (editValue === value) {
      setIsEditing(false);
      return;
    }

    setIsSaving(true);
    setError(null);

    try {
      await onSave(editValue);
      setIsEditing(false);
      setShowSuccess(true);
      if (successTimerRef.current) clearTimeout(successTimerRef.current);
      successTimerRef.current = setTimeout(() => {
        successTimerRef.current = null;
        setShowSuccess(false);
      }, 2000);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to save');
      // Revert to original value on error
      setEditValue(value);
    } finally {
      setIsSaving(false);
    }
  }, [editValue, value, validate, onSave, cancelPendingBlurSave]);

  const handleKeyDown = useCallback(
    (event: React.KeyboardEvent) => {
      if (event.key === 'Enter' && inputType !== 'textarea') {
        event.preventDefault();
        handleSave();
      } else if (event.key === 'Escape') {
        event.preventDefault();
        handleCancel();
      }
    },
    [inputType, handleSave, handleCancel]
  );

  const handleBlur = useCallback(
    (event: React.FocusEvent<HTMLInputElement | HTMLTextAreaElement | HTMLSelectElement>) => {
      // Clicking Save/Cancel moves focus inside this field before the click.
      // Those controls own the decision; scheduling an autosave here made
      // Cancel save the canceled value 150ms later from a stale closure.
      if (event.relatedTarget instanceof Node && rootRef.current?.contains(event.relatedTarget)) {
        return;
      }
      cancelPendingBlurSave();
      blurSaveTimerRef.current = setTimeout(() => {
        blurSaveTimerRef.current = null;
        if (isEditing && !isSaving) void handleSave();
      }, 150);
    },
    [isEditing, isSaving, handleSave, cancelPendingBlurSave]
  );

  const isEmpty = !value;
  const displayValue = isEmpty ? placeholder : value;

  return (
    <div
      ref={rootRef}
      className={clsx(
        'flex flex-col gap-1 py-2',
        'border-b last:border-b-0 border-border/30',
        className
      )}
    >
      {/* Label */}
      <span className="text-xs font-medium text-text-secondary">{label}</span>

      {/* Value / Edit mode */}
      {isEditing ? (
        <div className="flex flex-col gap-2">
          <div className="flex items-start gap-2">
            {/* Input based on type */}
            {inputType === 'textarea' ? (
              <textarea
                ref={inputRef as React.RefObject<HTMLTextAreaElement>}
                value={editValue}
                onChange={(e) => setEditValue(e.target.value)}
                onKeyDown={handleKeyDown}
                onBlur={handleBlur}
                disabled={isSaving}
                rows={3}
                className={clsx(
                  'flex-1 px-2 py-1 text-sm rounded',
                  'bg-[var(--surface-bg)] text-text border border-border',
                  'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary',
                  'resize-none',
                  error && 'border-status-error-text focus-visible:ring-status-error-text'
                )}
              />
            ) : inputType === 'dropdown' ? (
              <select
                ref={inputRef as React.RefObject<HTMLSelectElement>}
                value={editValue}
                onChange={(e) => setEditValue(e.target.value)}
                onKeyDown={handleKeyDown}
                onBlur={handleBlur}
                disabled={isSaving}
                className={clsx(
                  'flex-1 px-2 py-1 text-sm rounded',
                  'bg-[var(--surface-bg)] text-text border border-border',
                  'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary',
                  error && 'border-status-error-text focus-visible:ring-status-error-text'
                )}
              >
                {options.map((opt) => (
                  <option key={opt.value} value={opt.value}>
                    {opt.label}
                  </option>
                ))}
              </select>
            ) : inputType === 'date' ? (
              <input
                ref={inputRef as React.RefObject<HTMLInputElement>}
                type="date"
                value={editValue}
                onChange={(e) => setEditValue(e.target.value)}
                onKeyDown={handleKeyDown}
                onBlur={handleBlur}
                disabled={isSaving}
                className={clsx(
                  'flex-1 px-2 py-1 text-sm rounded',
                  'bg-[var(--surface-bg)] text-text border border-border',
                  'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary',
                  error && 'border-status-error-text focus-visible:ring-status-error-text'
                )}
              />
            ) : (
              <input
                ref={inputRef as React.RefObject<HTMLInputElement>}
                type="text"
                value={editValue}
                onChange={(e) => setEditValue(e.target.value)}
                onKeyDown={handleKeyDown}
                onBlur={handleBlur}
                disabled={isSaving}
                className={clsx(
                  'flex-1 px-2 py-1 text-sm rounded',
                  'bg-[var(--surface-bg)] text-text border border-border',
                  'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary',
                  error && 'border-status-error-text focus-visible:ring-status-error-text'
                )}
              />
            )}

            {/* Action buttons */}
            <div className="flex gap-1">
              <button
                type="button"
                onClick={handleSave}
                disabled={isSaving}
                aria-label={t('ACTIONS.SAVE')}
                className={clsx(
                  'p-1 rounded',
                  'text-status-success-text hover:bg-status-success-bg',
                  'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-status-success-text',
                  'disabled:opacity-50'
                )}
              >
                {isSaving ? (
                  <Loader2 className="w-4 h-4 animate-spin" />
                ) : (
                  <Check className="w-4 h-4" />
                )}
              </button>
              <button
                type="button"
                onClick={handleCancel}
                disabled={isSaving}
                aria-label={t('ACTIONS.CANCEL')}
                className={clsx(
                  'p-1 rounded',
                  'text-status-error-text hover:bg-status-error-bg',
                  'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-status-error-text',
                  'disabled:opacity-50'
                )}
              >
                <X className="w-4 h-4" />
              </button>
            </div>
          </div>

          {/* Error message */}
          {error && <span className="text-xs text-status-error-text">{error}</span>}
        </div>
      ) : (
        <div className="flex items-start gap-2 group">
          {/* Display value */}
          <span
            className={clsx(
              'flex-1 text-sm break-all',
              isEmpty ? 'italic text-text-secondary/50' : 'text-text',
              showSuccess && 'text-status-success-text'
            )}
          >
            {showSuccess ? (
              <span className="flex items-center gap-1">
                <Check className="w-4 h-4" />
                {t('FIELD.SAVED')}
              </span>
            ) : (
              displayValue
            )}
          </span>

          {/* Edit/Lock icon */}
          {isEditable ? (
            <button
              type="button"
              onClick={handleStartEdit}
              aria-label={t('FIELD.EDIT_FIELD', { label })}
              className={clsx(
                'flex-shrink-0 p-1 rounded',
                'opacity-0 group-hover:opacity-100',
                'transition-opacity duration-150',
                'text-text-secondary hover:text-text',
                'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary focus-visible:opacity-100'
              )}
            >
              <Pencil className="w-4 h-4" aria-hidden="true" />
            </button>
          ) : (
            <span
              className="flex-shrink-0 p-1 text-text-secondary/30"
              aria-label={t('ACCESSIBILITY.READ_ONLY_FIELD')}
            >
              <Lock className="w-4 h-4" aria-hidden="true" />
            </span>
          )}
        </div>
      )}
    </div>
  );
}
