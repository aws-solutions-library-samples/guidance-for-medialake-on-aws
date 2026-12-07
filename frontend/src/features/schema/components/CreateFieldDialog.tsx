/**
 * Create a Field.
 *
 * The dialog owns its form state and validity; the page owns the mutation — the same split
 * every other admin dialog in this codebase uses.
 *
 * **The capability floor is on the form, not behind an "advanced" disclosure**, and that is
 * deliberate. The floor is a CEILING on what any mount may later ask of the field, and it can
 * only ever be tightened, never widened. A field created without `searchable` can never be
 * searched anywhere it is mounted, and the remedy is a new field rather than an edit — so
 * hiding these four checkboxes would hide the one decision made here that cannot be undone.
 */

import { useState } from 'react';

import { useI18n } from '@/i18n';
import {
  Button,
  Checkbox,
  Dialog,
  Input,
  Select,
  SelectItem,
  ignoreCleared,
} from '@/shared/components/ui/primitives';

import { FIELD_TYPES, type CreateFieldInput } from '../types';

interface CreateFieldDialogProps {
  isOpen: boolean;
  onClose: () => void;
  onSubmit: (input: CreateFieldInput) => void;
  isPending: boolean;
}

/** Types that take a unit — showing the input for a boolean would be noise. */
const UNIT_BEARING_TYPES = new Set(['number', 'integer']);

/** Types whose members need their own declared type before a mapping can be generated. */
const ITEM_TYPE_BEARING_TYPES = new Set(['array']);

export function CreateFieldDialog({
  isOpen,
  onClose,
  onSubmit,
  isPending,
}: CreateFieldDialogProps) {
  const { t } = useI18n(['schema', 'common']);

  const [displayName, setDisplayName] = useState('');
  const [type, setType] = useState<string>('string');
  const [description, setDescription] = useState('');
  const [unit, setUnit] = useState('');
  const [itemType, setItemType] = useState<string>('string');
  const [editable, setEditable] = useState(true);
  const [searchable, setSearchable] = useState(true);
  const [filterable, setFilterable] = useState(true);
  const [sortable, setSortable] = useState(false);

  const needsItemType = ITEM_TYPE_BEARING_TYPES.has(type);
  const isValid = displayName.trim().length > 0;

  const reset = () => {
    setDisplayName('');
    setType('string');
    setDescription('');
    setUnit('');
    setItemType('string');
    setEditable(true);
    setSearchable(true);
    setFilterable(true);
    setSortable(false);
  };

  const handleClose = () => {
    reset();
    onClose();
  };

  const handleSubmit = () => {
    if (!isValid) return;
    const input: CreateFieldInput = {
      type,
      displayName: displayName.trim(),
      capabilityFloor: { editable, searchable, filterable, sortable },
    };
    if (description.trim()) input.description = description.trim();
    if (unit.trim() && UNIT_BEARING_TYPES.has(type)) input.unit = unit.trim();
    // An array with no declared item type cannot be mapped — the generator refuses it
    // rather than guessing, so send it as a constraint the same way the API expects.
    if (needsItemType) input.constraints = { items: itemType };
    onSubmit(input);
  };

  const typeItems = FIELD_TYPES.map((value) => ({ id: value, label: value }));

  return (
    <Dialog isOpen={isOpen} onClose={handleClose} size="lg" aria-label={t('FIELDS.CREATE_TITLE')}>
      <h2 className="text-lg font-semibold text-text">{t('FIELDS.CREATE_TITLE')}</h2>
      <p className="mt-1 text-sm text-text-secondary">{t('FIELDS.CREATE_DESC')}</p>

      <div className="mt-4 space-y-4">
        <Input
          label={t('FIELDS.FIELD_DISPLAY_NAME')}
          placeholder={t('FIELDS.FIELD_DISPLAY_NAME_PLACEHOLDER')}
          value={displayName}
          onChange={setDisplayName}
          autoFocus
        />

        <div className="grid grid-cols-2 gap-4">
          <Select
            label={t('FIELDS.FIELD_TYPE')}
            items={typeItems}
            selectedKey={type}
            onSelectionChange={ignoreCleared((key) => setType(String(key)))}
          >
            {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
          </Select>

          {needsItemType && (
            <Select
              label={t('FIELDS.FIELD_ITEM_TYPE')}
              items={typeItems}
              selectedKey={itemType}
              onSelectionChange={ignoreCleared((key) => setItemType(String(key)))}
            >
              {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
            </Select>
          )}

          {UNIT_BEARING_TYPES.has(type) && (
            <Input
              label={t('FIELDS.FIELD_UNIT')}
              placeholder={t('FIELDS.FIELD_UNIT_PLACEHOLDER')}
              value={unit}
              onChange={setUnit}
            />
          )}
        </div>

        <Input
          label={t('FIELDS.FIELD_DESCRIPTION')}
          placeholder={t('FIELDS.FIELD_DESCRIPTION_PLACEHOLDER')}
          value={description}
          onChange={setDescription}
        />

        <fieldset className="rounded-lg border border-border p-3">
          <legend className="px-1 text-xs font-semibold uppercase tracking-wide text-text-secondary">
            {t('FIELDS.CAPABILITY_FLOOR')}
          </legend>
          <p className="mb-2 text-xs text-text-secondary">{t('FIELDS.CAPABILITY_FLOOR_HINT')}</p>
          <div className="grid grid-cols-2 gap-2">
            <Checkbox isSelected={editable} onChange={setEditable}>
              {t('FIELDS.CAPABILITY.EDITABLE')}
            </Checkbox>
            <Checkbox isSelected={searchable} onChange={setSearchable}>
              {t('FIELDS.CAPABILITY.SEARCHABLE')}
            </Checkbox>
            <Checkbox isSelected={filterable} onChange={setFilterable}>
              {t('FIELDS.CAPABILITY.FILTERABLE')}
            </Checkbox>
            <Checkbox isSelected={sortable} onChange={setSortable}>
              {t('FIELDS.CAPABILITY.SORTABLE')}
            </Checkbox>
          </div>
        </fieldset>
      </div>

      <div className="flex justify-end gap-2 pt-6">
        <Button variant="ghost" onPress={handleClose}>
          {t('common:ACTIONS.CANCEL')}
        </Button>
        <Button variant="primary" onPress={handleSubmit} isDisabled={!isValid || isPending}>
          {isPending ? t('COMMON.SAVING') : t('FIELDS.CREATE_SUBMIT')}
        </Button>
      </div>
    </Dialog>
  );
}
