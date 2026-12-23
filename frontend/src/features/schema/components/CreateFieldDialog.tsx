/**
 * Create a Field.
 *
 * The dialog owns its form state and validity; the page owns the mutation — the same split
 * every other admin dialog in this codebase uses.
 *
 * **The capability floor is on the form, not behind an "advanced" disclosure**, and that is
 * deliberate. The floor is a CEILING on what any block may later ask of the field, and it can
 * only ever be tightened, never widened. A field created without `searchable` can never be
 * searched in any block that uses it, and the remedy is a new field rather than an edit — so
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

import { cleanDisplayNames, takesUnit, type FieldUnit } from '../domain';
import { FIELD_TYPES, type CreateFieldInput } from '../types';
import { DisplayNameRows, UnitSelect } from './FieldPresentationInputs';

interface CreateFieldDialogProps {
  isOpen: boolean;
  onClose: () => void;
  onSubmit: (input: CreateFieldInput) => void;
  isPending: boolean;
  /** The server's refusal of the last attempt, shown in the dialog. */
  error?: string | null;
}

/** Types whose members need their own declared type before a mapping can be generated. */
const ITEM_TYPE_BEARING_TYPES = new Set(['array']);

export function CreateFieldDialog({
  isOpen,
  onClose,
  onSubmit,
  isPending,
  error,
}: CreateFieldDialogProps) {
  const { t } = useI18n(['schema', 'common']);

  const [displayName, setDisplayName] = useState('');
  const [type, setType] = useState<string>('string');
  const [description, setDescription] = useState('');
  const [unit, setUnit] = useState<FieldUnit | null>(null);
  const [displayNames, setDisplayNames] = useState<Record<string, string>>({});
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
    setUnit(null);
    setDisplayNames({});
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
    // A unit is one of the closed set and only a number or integer field takes one.
    if (unit && takesUnit(type)) input.unit = unit;
    const names = cleanDisplayNames(displayNames);
    if (Object.keys(names).length > 0) input.displayNames = names;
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

          {takesUnit(type) && <UnitSelect value={unit} onChange={setUnit} />}
        </div>

        <p className="text-xs text-text-secondary">
          {type === 'openMap'
            ? t('FIELDS.KIND_OPEN_MAP_HINT')
            : type === 'object'
              ? t('FIELDS.KIND_OBJECT_HINT')
              : t('FIELDS.TYPE_FIXED')}
        </p>

        <DisplayNameRows value={displayNames} onChange={setDisplayNames} />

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

        {error && (
          <p className="rounded-md bg-danger/10 px-3 py-2 text-sm text-danger" role="alert">
            {error}
          </p>
        )}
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
