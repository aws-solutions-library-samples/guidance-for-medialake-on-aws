/**
 * CollectionFieldsDropdown — choose which metadata a collection card shows.
 *
 * The collections counterpart to {@link FieldsDropdown}, following the same
 * Popover + Checkbox shape so the two controls behave identically. Separate rather
 * than shared because they operate on different registries: asset fields are
 * `MetadataFieldId` (filename, file type, codec…), collection fields are
 * `CollectionFieldId` (description, owner, tags, dates). The preferences store already
 * discriminates the two through its `cardType` parameter, so only presentation is
 * duplicated, never state.
 *
 * Toggles only, no drag-to-reorder. The asset version reorders because an asset card
 * renders its fields as a list where order is the only thing distinguishing them. A
 * collection card places each field in a fixed slot — owner inline, timestamp
 * right-aligned — so an order the card cannot honour would be a control that pretends
 * to do something.
 */

import { SlidersHorizontal } from 'lucide-react';
import { Button, Checkbox, Popover } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { useCollectionFields, useCardPreferencesActions } from '@/stores/cardPreferencesStore';
import {
  ALL_COLLECTION_FIELDS,
  COLLECTION_FIELD_LABEL_KEYS,
  type CollectionFieldId,
} from './fields/registry';

export interface CollectionFieldsDropdownProps {
  className?: string;
  /** Restrict the editable set (defaults to every collection field). */
  availableFields?: CollectionFieldId[];
}

/**
 * `name` is excluded from the toggles: a card with no name is not a card, so offering
 * to hide it is offering to break the view.
 */
const ALWAYS_SHOWN: readonly CollectionFieldId[] = ['name'];

export function CollectionFieldsDropdown({
  className,
  availableFields,
}: CollectionFieldsDropdownProps) {
  const { t } = useI18n(['collections', 'common']);
  const selected = useCollectionFields();
  const { setFieldVisible, setFields, resetFields } = useCardPreferencesActions();

  const editable = (availableFields ?? ALL_COLLECTION_FIELDS).filter(
    (id) => !ALWAYS_SHOWN.includes(id)
  );

  return (
    <Popover
      placement="bottom end"
      className={className}
      trigger={
        <Button
          variant="ghost"
          size="sm"
          aria-label={t('common:LABELS.METADATA_FIELDS')}
          data-testid="collection-fields-trigger"
        >
          <SlidersHorizontal className="h-4 w-4" />
          <span className="hidden sm:inline">{t('common:LABELS.FIELDS')}</span>
        </Button>
      }
    >
      <div className="flex w-56 flex-col gap-1 p-2" data-testid="collection-fields-panel">
        <div className="flex items-center justify-between px-1 pb-1">
          <span className="text-xs font-medium uppercase tracking-wide text-text-secondary">
            {t('common:LABELS.FIELDS')}
          </span>
          <div className="flex gap-1">
            <Button
              variant="ghost"
              size="sm"
              className="!h-6 !px-1.5 text-xs"
              // Keep `name` in the set: it is not offered as a toggle, so dropping it
              // here would hide it with no way to switch it back on.
              onPress={() => setFields('collection', [...ALWAYS_SHOWN, ...editable])}
              data-testid="collection-fields-select-all"
            >
              {t('common:ACTIONS.SELECT_ALL')}
            </Button>
            <Button
              variant="ghost"
              size="sm"
              className="!h-6 !px-1.5 text-xs"
              onPress={() => resetFields('collection')}
              data-testid="collection-fields-reset"
            >
              {t('common:ACTIONS.RESET')}
            </Button>
          </div>
        </div>

        {editable.map((id) => (
          <Checkbox
            key={id}
            isSelected={selected.includes(id)}
            onChange={(isSelected) => setFieldVisible('collection', id, isSelected)}
            data-testid={`collection-field-${id}`}
          >
            {t(COLLECTION_FIELD_LABEL_KEYS[id])}
          </Checkbox>
        ))}
      </div>
    </Popover>
  );
}
