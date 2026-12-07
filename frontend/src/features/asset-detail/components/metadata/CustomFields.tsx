/**
 * CustomFields Component
 *
 * A component for managing dynamic user-defined metadata fields.
 *
 * @requirements 11.7
 */

import { useState, useCallback } from 'react';
import { clsx } from 'clsx';
import { useI18n } from '@/i18n';
import { Plus, Trash2, Pencil, Check, X } from 'lucide-react';

export interface CustomField {
  key: string;
  value: string;
}

export interface CustomFieldsProps {
  /** Current custom fields */
  fields: Record<string, string>;
  /** Whether the fields are editable */
  isEditable: boolean;
  /** Callback when fields change */
  onChange: (fields: Record<string, string>) => void;
  /** Maximum number of custom fields allowed */
  maxFields?: number;
  /** Optional className for additional styling */
  className?: string;
}

export function CustomFields({
  fields,
  isEditable,
  onChange,
  maxFields = 10,
  className,
}: CustomFieldsProps) {
  const { t } = useI18n(['assets', 'common']);
  const [isAdding, setIsAdding] = useState(false);
  const [editingKey, setEditingKey] = useState<string | null>(null);
  const [newKey, setNewKey] = useState('');
  const [newValue, setNewValue] = useState('');
  const [editValue, setEditValue] = useState('');

  const fieldEntries = Object.entries(fields);
  const canAddMore = fieldEntries.length < maxFields;

  const handleAddField = useCallback(() => {
    const trimmedKey = newKey.trim();
    const trimmedValue = newValue.trim();

    if (!trimmedKey || !trimmedValue) return;
    if (fields[trimmedKey] !== undefined) return; // Key already exists

    onChange({ ...fields, [trimmedKey]: trimmedValue });
    setNewKey('');
    setNewValue('');
    setIsAdding(false);
  }, [newKey, newValue, fields, onChange]);

  const handleRemoveField = useCallback(
    (key: string) => {
      const newFields = { ...fields };
      delete newFields[key];
      onChange(newFields);
    },
    [fields, onChange]
  );

  const handleStartEdit = useCallback((key: string, value: string) => {
    setEditingKey(key);
    setEditValue(value);
  }, []);

  const handleSaveEdit = useCallback(
    (key: string) => {
      const trimmedValue = editValue.trim();
      if (!trimmedValue) return;

      onChange({ ...fields, [key]: trimmedValue });
      setEditingKey(null);
      setEditValue('');
    },
    [editValue, fields, onChange]
  );

  const handleCancelEdit = useCallback(() => {
    setEditingKey(null);
    setEditValue('');
  }, []);

  const handleCancelAdd = useCallback(() => {
    setIsAdding(false);
    setNewKey('');
    setNewValue('');
  }, []);

  const handleKeyDown = useCallback(
    (event: React.KeyboardEvent, action: 'add' | 'edit', key?: string) => {
      if (event.key === 'Enter') {
        event.preventDefault();
        if (action === 'add') {
          handleAddField();
        } else if (key) {
          handleSaveEdit(key);
        }
      } else if (event.key === 'Escape') {
        event.preventDefault();
        if (action === 'add') {
          handleCancelAdd();
        } else {
          handleCancelEdit();
        }
      }
    },
    [handleAddField, handleSaveEdit, handleCancelAdd, handleCancelEdit]
  );

  return (
    <div
      className={clsx(
        'flex flex-col gap-2 py-2',
        'border-b last:border-b-0 border-border',
        className
      )}
    >
      {/* Label */}
      <div className="flex items-center justify-between">
        <span className="text-xs font-medium text-text-secondary">
          {t('CUSTOM_FIELDS.TITLE')}
          {fieldEntries.length > 0 && (
            <span className="ml-1 text-xs text-text-secondary/60">
              ({fieldEntries.length}
              {maxFields < Infinity ? `/${maxFields}` : ''})
            </span>
          )}
        </span>

        {/* Add button */}
        {isEditable && canAddMore && !isAdding && (
          <button
            type="button"
            onClick={() => setIsAdding(true)}
            aria-label={t('CUSTOM_FIELDS.ADD')}
            className={clsx(
              'p-1 rounded',
              'text-text-secondary hover:text-text hover:bg-surface',
              'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary',
              'transition-colors duration-150'
            )}
          >
            <Plus className="w-4 h-4" aria-hidden="true" />
          </button>
        )}
      </div>

      {/* Fields list */}
      <div className="flex flex-col gap-1">
        {fieldEntries.map(([key, value]) => (
          <div key={key} className="flex items-start gap-2 py-1.5 px-2 rounded bg-surface">
            {editingKey === key ? (
              // Edit mode
              <div className="flex-1 flex flex-col gap-1">
                <span className="text-xs font-medium text-text-secondary">{key}</span>
                <div className="flex items-center gap-2">
                  <input
                    type="text"
                    value={editValue}
                    onChange={(e) => setEditValue(e.target.value)}
                    onKeyDown={(e) => handleKeyDown(e, 'edit', key)}
                    autoFocus
                    className={clsx(
                      'flex-1 px-2 py-1 text-sm rounded',
                      'bg-surface text-text border-border',
                      'border focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary'
                    )}
                  />
                  <button
                    type="button"
                    onClick={() => handleSaveEdit(key)}
                    aria-label={t('ACTIONS.SAVE')}
                    className="p-1 text-status-success-text hover:bg-status-success-bg rounded"
                  >
                    <Check className="w-4 h-4" />
                  </button>
                  <button
                    type="button"
                    onClick={handleCancelEdit}
                    aria-label={t('ACTIONS.CANCEL')}
                    className="p-1 text-status-error-text hover:bg-status-error-bg rounded"
                  >
                    <X className="w-4 h-4" />
                  </button>
                </div>
              </div>
            ) : (
              // Display mode
              <>
                <div className="flex-1 min-w-0">
                  <span className="text-xs font-medium text-text-secondary">{key}</span>
                  <p className="text-sm text-text break-all">{value}</p>
                </div>
                {isEditable && (
                  <div className="flex gap-1">
                    <button
                      type="button"
                      onClick={() => handleStartEdit(key, value)}
                      aria-label={`Edit ${key}`}
                      className={clsx(
                        'p-1 rounded',
                        'text-text-secondary hover:text-text',
                        'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary'
                      )}
                    >
                      <Pencil className="w-3 h-3" />
                    </button>
                    <button
                      type="button"
                      onClick={() => handleRemoveField(key)}
                      aria-label={`Remove ${key}`}
                      className={clsx(
                        'p-1 rounded',
                        'text-text-secondary hover:text-status-error-text',
                        'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-status-error-text'
                      )}
                    >
                      <Trash2 className="w-3 h-3" />
                    </button>
                  </div>
                )}
              </>
            )}
          </div>
        ))}

        {/* Empty state */}
        {fieldEntries.length === 0 && !isAdding && (
          <span className="text-sm italic text-text-secondary/60 py-1">
            {t('CUSTOM_FIELDS.EMPTY')}
          </span>
        )}

        {/* Add new field form */}
        {isAdding && (
          <div className="flex flex-col gap-2 py-2 px-2 rounded bg-surface">
            <input
              type="text"
              value={newKey}
              onChange={(e) => setNewKey(e.target.value)}
              onKeyDown={(e) => handleKeyDown(e, 'add')}
              placeholder={t('PLACEHOLDERS.FIELD_NAME')}
              autoFocus
              className={clsx(
                'px-2 py-1 text-sm rounded',
                'bg-surface text-text border-border placeholder-text-secondary/50',
                'border focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary'
              )}
            />
            <input
              type="text"
              value={newValue}
              onChange={(e) => setNewValue(e.target.value)}
              onKeyDown={(e) => handleKeyDown(e, 'add')}
              placeholder={t('PLACEHOLDERS.FIELD_VALUE')}
              className={clsx(
                'px-2 py-1 text-sm rounded',
                'bg-surface text-text border-border placeholder-text-secondary/50',
                'border focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary'
              )}
            />
            <div className="flex justify-end gap-2">
              <button
                type="button"
                onClick={handleCancelAdd}
                className="px-2 py-1 text-sm rounded text-text-secondary hover:bg-surface"
              >
                {t('ACTIONS.CANCEL')}
              </button>
              <button
                type="button"
                onClick={handleAddField}
                disabled={!newKey.trim() || !newValue.trim()}
                className={clsx(
                  'px-2 py-1 text-sm rounded',
                  'bg-primary text-text-on-primary hover:bg-primary/90',
                  'disabled:opacity-50 disabled:cursor-not-allowed'
                )}
              >
                {t('ACTIONS.ADD')}
              </button>
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
