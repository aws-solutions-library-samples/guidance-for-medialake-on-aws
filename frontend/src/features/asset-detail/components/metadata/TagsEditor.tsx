/**
 * TagsEditor Component
 *
 * An editor for array-type metadata fields (tags).
 * Supports add, remove, and reorder operations.
 *
 * @requirements 11.7
 */

import { useState, useCallback, useRef } from 'react';
import { clsx } from 'clsx';
import { useI18n } from '@/i18n';
import { X, Plus, GripVertical } from 'lucide-react';

export interface TagsEditorProps {
  /** Field label */
  label: string;
  /** Current tags */
  tags: string[];
  /** Whether the field is editable */
  isEditable: boolean;
  /** Callback when tags change */
  onChange: (tags: string[]) => void;
  /** Placeholder for new tag input */
  placeholder?: string;
  /** Maximum number of tags allowed */
  maxTags?: number;
  /** Optional className for additional styling */
  className?: string;
}

export function TagsEditor({
  label,
  tags,
  isEditable,
  onChange,
  placeholder,
  maxTags = 20,
  className,
}: TagsEditorProps) {
  const { t } = useI18n('assets');
  const [newTag, setNewTag] = useState('');
  const [draggedIndex, setDraggedIndex] = useState<number | null>(null);
  const inputRef = useRef<HTMLInputElement>(null);

  const handleAddTag = useCallback(() => {
    const trimmedTag = newTag.trim();
    if (!trimmedTag) return;
    if (tags.includes(trimmedTag)) return;
    if (tags.length >= maxTags) return;

    onChange([...tags, trimmedTag]);
    setNewTag('');
    inputRef.current?.focus();
  }, [newTag, tags, maxTags, onChange]);

  const handleRemoveTag = useCallback(
    (index: number) => {
      const newTags = tags.filter((_, i) => i !== index);
      onChange(newTags);
    },
    [tags, onChange]
  );

  const handleKeyDown = useCallback(
    (event: React.KeyboardEvent) => {
      if (event.key === 'Enter') {
        event.preventDefault();
        handleAddTag();
      }
    },
    [handleAddTag]
  );

  // Drag and drop handlers
  const handleDragStart = useCallback((index: number) => {
    setDraggedIndex(index);
  }, []);

  const handleDragOver = useCallback(
    (event: React.DragEvent, index: number) => {
      event.preventDefault();
      if (draggedIndex === null || draggedIndex === index) return;

      const newTags = [...tags];
      const [draggedTag] = newTags.splice(draggedIndex, 1);
      newTags.splice(index, 0, draggedTag);
      onChange(newTags);
      setDraggedIndex(index);
    },
    [draggedIndex, tags, onChange]
  );

  const handleDragEnd = useCallback(() => {
    setDraggedIndex(null);
  }, []);

  const canAddMore = tags.length < maxTags;

  return (
    <div
      className={clsx(
        'flex flex-col gap-2 py-2',
        'border-b last:border-b-0 border-border',
        className
      )}
    >
      {/* Label */}
      <span className="text-xs font-medium text-text-secondary">
        {label}
        {tags.length > 0 && (
          <span className="ml-1 text-xs text-text-secondary/60">
            ({tags.length}
            {maxTags < Infinity ? `/${maxTags}` : ''})
          </span>
        )}
      </span>

      {/* Tags list */}
      <div className="flex flex-wrap gap-2">
        {tags.map((tag, index) => (
          <div
            key={`${tag}-${index}`}
            draggable={isEditable}
            onDragStart={() => handleDragStart(index)}
            onDragOver={(e) => handleDragOver(e, index)}
            onDragEnd={handleDragEnd}
            className={clsx(
              'flex items-center gap-1 px-2 py-1 rounded-full text-sm',
              'bg-surface text-text-secondary',
              'transition-all duration-150',
              draggedIndex === index && 'opacity-50 scale-95',
              isEditable && 'cursor-grab active:cursor-grabbing'
            )}
          >
            {isEditable && (
              <GripVertical className="w-3 h-3 text-text-secondary/50" aria-hidden="true" />
            )}
            <span className="truncate max-w-[150px]">{tag}</span>
            {isEditable && (
              <button
                type="button"
                onClick={() => handleRemoveTag(index)}
                aria-label={`Remove tag ${tag}`}
                className={clsx(
                  'p-0.5 rounded-full',
                  'text-text-secondary/70 hover:text-text hover:bg-surface',
                  'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary'
                )}
              >
                <X className="w-3 h-3" aria-hidden="true" />
              </button>
            )}
          </div>
        ))}

        {/* Empty state */}
        {tags.length === 0 && !isEditable && (
          <span className="text-sm italic text-text-secondary/60">{t('TAGS.NO_TAGS')}</span>
        )}
      </div>

      {/* Add tag input */}
      {isEditable && canAddMore && (
        <div className="flex items-center gap-2">
          <input
            ref={inputRef}
            type="text"
            value={newTag}
            onChange={(e) => setNewTag(e.target.value)}
            onKeyDown={handleKeyDown}
            placeholder={placeholder ?? t('PLACEHOLDERS.ADD_TAG')}
            className={clsx(
              'flex-1 px-2 py-1 text-sm rounded',
              'bg-surface text-text border-border placeholder-text-secondary/50',
              'border focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary'
            )}
          />
          <button
            type="button"
            onClick={handleAddTag}
            disabled={!newTag.trim()}
            aria-label={t('TAGS.ADD')}
            className={clsx(
              'p-1.5 rounded',
              'bg-surface hover:bg-surface/80 text-text-secondary hover:text-text',
              'disabled:opacity-50 disabled:cursor-not-allowed',
              'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary',
              'transition-colors duration-150'
            )}
          >
            <Plus className="w-4 h-4" aria-hidden="true" />
          </button>
        </div>
      )}

      {/* Max tags reached message */}
      {isEditable && !canAddMore && (
        <span className="text-xs text-text-secondary">{t('TAGS.MAX_REACHED')}</span>
      )}
    </div>
  );
}
