/**
 * BulkSelectionBar: what the selected items can be sent to. Remove takes them out of the
 * collection (a rule-fed item stays out, see the explanation under the grid); "Add to another
 * collection" opens the shared picker with the selection's refs.
 */

import { FolderPlus, Trash2, X } from 'lucide-react';
import { Button } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { CollectionActionSlot } from '../actions';
import type { CollectionSummary } from '../types';

export interface BulkSelectionBarProps {
  count: number;
  canRemove: boolean;
  canCopy: boolean;
  isRemoving: boolean;
  /** The collection's type actions for the `bulkBar` slot; none when absent. */
  actionCollection?: CollectionSummary;
  /** Ref keys of the selected items, sent to the slot's actions. */
  selection?: readonly string[];
  onRemove: () => void;
  onCopy: () => void;
  onClear: () => void;
}

export function BulkSelectionBar({
  count,
  canRemove,
  canCopy,
  isRemoving,
  actionCollection,
  selection = [],
  onRemove,
  onCopy,
  onClear,
}: BulkSelectionBarProps) {
  const { t } = useI18n(['collections', 'common']);
  if (count === 0) return null;
  return (
    <div
      role="toolbar"
      aria-label={t('ITEMS.BULK_LABEL')}
      className="sticky bottom-4 z-10 mx-auto flex w-fit items-center gap-2 rounded-full border border-[var(--color-border)] bg-[var(--surface-elevated-bg,var(--color-surface))] px-4 py-2 shadow-lg"
      data-testid="bulk-selection-bar"
    >
      <span
        className="text-sm text-[var(--color-text)]"
        aria-live="polite"
        data-testid="bulk-count"
      >
        {t('ITEMS.SELECTED', { count })}
      </span>
      {canCopy && (
        <Button variant="secondary" size="sm" onPress={onCopy} data-testid="bulk-copy">
          <FolderPlus className="mr-1 h-4 w-4" aria-hidden="true" />
          {t('ITEMS.ADD_TO_OTHER')}
        </Button>
      )}
      {actionCollection && (
        <CollectionActionSlot slot="bulkBar" collection={actionCollection} selection={selection} />
      )}
      {canRemove && (
        <Button
          variant="danger"
          size="sm"
          onPress={onRemove}
          isDisabled={isRemoving}
          isPending={isRemoving}
          data-testid="bulk-remove"
        >
          <Trash2 className="mr-1 h-4 w-4" aria-hidden="true" />
          {t('ITEMS.REMOVE_SELECTED')}
        </Button>
      )}
      <Button
        variant="ghost"
        size="sm"
        onPress={onClear}
        aria-label={t('ITEMS.CLEAR_SELECTION')}
        data-testid="bulk-clear"
      >
        <X className="h-4 w-4" />
      </Button>
    </div>
  );
}
