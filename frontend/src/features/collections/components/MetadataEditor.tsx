/**
 * MetadataEditor — free-form key/value metadata on a collection.
 *
 * The API stores `metadata` as an object and `tags` as a list, both updatable, so
 * this is a real capability rather than a placeholder.
 *
 * Keys are edited as a **list of pairs, not as a live object**. Editing an object
 * keyed by the input value means renaming a key remounts the row and loses focus
 * after every keystroke, and two blank keys collapse into one. The pair list is
 * converted to an object only on save, where duplicates are resolved
 * last-one-wins and blanks are dropped.
 */

import { Plus, Trash2 } from 'lucide-react';
import { Button, Input } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import type { MetadataPair } from './metadata-pairs';

export interface MetadataEditorProps {
  pairs: MetadataPair[];
  onChange: (pairs: MetadataPair[]) => void;
  tags: string;
  onTagsChange: (tags: string) => void;
}

export function MetadataEditor({ pairs, onChange, tags, onTagsChange }: MetadataEditorProps) {
  const { t } = useI18n(['collections', 'common']);

  const update = (rowId: string, patch: Partial<MetadataPair>) =>
    onChange(pairs.map((p) => (p.rowId === rowId ? { ...p, ...patch } : p)));

  return (
    <div className="space-y-3">
      <div>
        <Input
          label={t('METADATA.TAGS')}
          value={tags}
          onChange={onTagsChange}
          placeholder={t('METADATA.TAGS_PLACEHOLDER')}
          data-testid="metadata-tags"
        />
        <p className="mt-1 text-xs text-text-secondary">{t('METADATA.TAGS_HINT')}</p>
      </div>

      <div>
        <p className="mb-1 text-sm text-text">{t('METADATA.CUSTOM')}</p>
        {pairs.length === 0 ? (
          <p className="text-xs text-text-secondary" data-testid="metadata-empty">
            {t('METADATA.NONE')}
          </p>
        ) : (
          <ul className="space-y-2">
            {pairs.map((pair) => (
              <li key={pair.rowId} className="flex items-end gap-2" data-testid="metadata-row">
                <div className="flex-1">
                  <Input
                    aria-label={t('METADATA.KEY')}
                    value={pair.key}
                    onChange={(v) => update(pair.rowId, { key: v })}
                    placeholder={t('METADATA.KEY')}
                    data-testid="metadata-key"
                  />
                </div>
                <div className="flex-1">
                  <Input
                    aria-label={t('METADATA.VALUE')}
                    value={pair.value}
                    onChange={(v) => update(pair.rowId, { value: v })}
                    placeholder={t('METADATA.VALUE')}
                    data-testid="metadata-value"
                  />
                </div>
                <Button
                  variant="ghost"
                  size="sm"
                  onPress={() => onChange(pairs.filter((p) => p.rowId !== pair.rowId))}
                  aria-label={t('METADATA.REMOVE')}
                  data-testid="metadata-remove"
                >
                  <Trash2 className="h-4 w-4" />
                </Button>
              </li>
            ))}
          </ul>
        )}

        <Button
          variant="secondary"
          size="sm"
          className="mt-2"
          onPress={() =>
            onChange([
              ...pairs,
              // Unique row id so consecutive additions do not collide.
              { rowId: `new-${Date.now()}-${pairs.length}`, key: '', value: '' },
            ])
          }
          data-testid="metadata-add"
        >
          <Plus className="mr-1 h-4 w-4" />
          {t('METADATA.ADD')}
        </Button>
      </div>
    </div>
  );
}
