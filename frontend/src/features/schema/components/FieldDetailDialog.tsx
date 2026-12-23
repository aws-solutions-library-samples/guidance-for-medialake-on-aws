/**
 * One field: where it is used, its display text, and delete while unused.
 *
 * A field's type, and so its kind (`openMap` word-searched as one blob, `object` stored only),
 * is fixed when it is made: a different type means a new field. Only the display name and
 * description change in place (`PATCH` under `If-Match`). A field that a published version
 * uses cannot be deleted (`SCHEMA-075`): the version snapshots it. A system field is shared by
 * every tenant and is never deleted from here.
 */

import { useState } from 'react';

import { useI18n } from '@/i18n';
import { Button, Chip, Dialog, Input, toast } from '@/shared/components/ui/primitives';

import {
  preconditionFailure,
  schemaErrorMessage,
  useDeleteSchemaField,
  useUpdateSchemaField,
} from '../api';
import {
  cleanDisplayNames,
  cleanValueNames,
  enumValuesOf,
  takesUnit,
  type FieldUnit,
} from '../domain';
import type { SchemaField } from '../types';
import { DisplayNameRows, UnitSelect, ValueNameRows } from './FieldPresentationInputs';

interface FieldDetailDialogProps {
  field: SchemaField;
  /** May change this field's display text (`schemas:update` and the record's origin). */
  canEdit: boolean;
  /** Holds `schemas:delete`. */
  canDelete: boolean;
  onClose: () => void;
}

export function FieldDetailDialog({ field, canEdit, canDelete, onClose }: FieldDetailDialogProps) {
  const { t } = useI18n(['schema', 'common']);
  const update = useUpdateSchemaField();
  const remove = useDeleteSchemaField();
  const [displayName, setDisplayName] = useState(field.displayName);
  const [description, setDescription] = useState(field.description);
  const [unit, setUnit] = useState<FieldUnit | null>(field.unit ?? null);
  const [valueNames, setValueNames] = useState<Record<string, Record<string, string>>>(
    field.valueNames ?? {}
  );
  const [displayNames, setDisplayNames] = useState<Record<string, string>>(
    field.displayNames ?? {}
  );
  const [error, setError] = useState<string | null>(null);
  const [confirmDelete, setConfirmDelete] = useState(false);

  const usedBy = field.referencedByPublishedMajors ?? [];
  const used = field.immutable || usedBy.length > 0;
  const deleteReason =
    field.origin === 'system' ? t('FIELDS.DELETE_SYSTEM') : used ? t('FIELDS.DELETE_USED') : null;
  // An open enum has no value list; its rows are the values the catalog already names.
  const declaredValues = field.type === 'enum' ? enumValuesOf(field.constraints) : [];
  const enumValues =
    declaredValues.length > 0 ? declaredValues : Object.keys(field.valueNames ?? {});
  const valuesNow = cleanValueNames(valueNames);
  const valuesThen = cleanValueNames(field.valueNames ?? {});
  const namesNow = cleanDisplayNames(displayNames);
  const namesThen = cleanDisplayNames(field.displayNames ?? {});
  const changed =
    displayName.trim() !== field.displayName ||
    description.trim() !== field.description ||
    (!used && takesUnit(field.type) && unit !== (field.unit ?? null)) ||
    JSON.stringify(namesNow) !== JSON.stringify(namesThen) ||
    JSON.stringify(valuesNow) !== JSON.stringify(valuesThen);
  const title = field.displayName || field.fieldId;

  const save = () => {
    setError(null);
    update.mutate(
      {
        fieldId: field.fieldId,
        displayName: displayName.trim(),
        description: description.trim(),
        displayNames: namesNow,
        // An enum field only: names for its own values, the whole map replaced.
        ...(field.type === 'enum' ? { valueNames: valuesNow } : {}),
        // Frozen once a published version references the field, so it is not sent then.
        ...(!used && takesUnit(field.type) ? { unit } : {}),
      },
      {
        onSuccess: () => {
          toast.success(t('FIELDS.UPDATED'));
          onClose();
        },
        onError: (failure) =>
          setError(
            preconditionFailure(failure) === 'stale'
              ? t('FIELDS.STALE')
              : schemaErrorMessage(failure, t('FIELDS.UPDATE_FAILED'))
          ),
      }
    );
  };

  const runDelete = () => {
    setError(null);
    remove.mutate(field.fieldId, {
      onSuccess: () => {
        toast.success(t('FIELDS.DELETED', { name: title }));
        onClose();
      },
      onError: (failure) => setError(schemaErrorMessage(failure, t('FIELDS.DELETE_FAILED'))),
    });
  };

  return (
    <Dialog isOpen onClose={onClose} size="lg" aria-label={title}>
      <h2 className="text-lg font-semibold text-text">{title}</h2>
      <div className="mt-2 flex flex-wrap items-center gap-2 text-xs text-text-secondary">
        <Chip size="sm" variant="soft">
          {field.type}
        </Chip>
        <Chip size="sm" variant={field.origin === 'system' ? 'accent' : 'soft'}>
          {field.origin === 'system' ? t('COMMON.PLATFORM') : t('COMMON.TENANT')}
        </Chip>
        <span className="font-mono">{field.fieldId}</span>
      </div>
      <p className="mt-2 text-xs text-text-secondary">{t('FIELDS.TYPE_FIXED')}</p>

      <div className="mt-4 space-y-3">
        <Input
          label={t('FIELDS.FIELD_DISPLAY_NAME')}
          value={displayName}
          isDisabled={!canEdit}
          onChange={setDisplayName}
        />
        <Input
          label={t('FIELDS.FIELD_DESCRIPTION')}
          value={description}
          isDisabled={!canEdit}
          onChange={setDescription}
        />
        {takesUnit(field.type) && (
          <UnitSelect value={unit} frozen={used} isDisabled={!canEdit} onChange={setUnit} />
        )}
        <DisplayNameRows value={displayNames} isDisabled={!canEdit} onChange={setDisplayNames} />
        {field.type === 'enum' && (
          <ValueNameRows
            values={enumValues}
            value={valueNames}
            isDisabled={!canEdit}
            onChange={setValueNames}
          />
        )}
      </div>

      <section className="mt-4" aria-label={t('FIELDS.USED_BY')}>
        <h3 className="mb-1 text-sm font-semibold text-text">{t('FIELDS.USED_BY')}</h3>
        {usedBy.length === 0 ? (
          <p className="text-xs text-text-secondary">
            {field.immutable ? t('FIELDS.USED_BY_UNLISTED') : t('FIELDS.USED_BY_NONE')}
          </p>
        ) : (
          <ul className="space-y-1">
            {usedBy.map((entry) => (
              <li key={entry} className="font-mono text-xs text-text-secondary">
                {entry}
              </li>
            ))}
          </ul>
        )}
      </section>

      {error && (
        <p className="mt-3 rounded-md bg-danger/10 px-3 py-2 text-sm text-danger" role="alert">
          {error}
        </p>
      )}

      {confirmDelete ? (
        <div className="mt-4 space-y-2 rounded-lg border border-danger/40 p-3">
          <p className="text-sm text-text">{t('FIELDS.DELETE_CONFIRM', { name: title })}</p>
          <div className="flex justify-end gap-2">
            <Button variant="ghost" size="sm" onPress={() => setConfirmDelete(false)}>
              {t('common:ACTIONS.CANCEL')}
            </Button>
            <Button variant="danger" size="sm" onPress={runDelete} isDisabled={remove.isPending}>
              {t('common:ACTIONS.DELETE')}
            </Button>
          </div>
        </div>
      ) : (
        <div className="flex flex-wrap items-center justify-between gap-2 pt-6">
          <div className="flex items-center gap-2">
            {canDelete && (
              <Button
                variant="danger"
                size="sm"
                onPress={() => setConfirmDelete(true)}
                isDisabled={Boolean(deleteReason)}
                aria-describedby={deleteReason ? 'field-delete-reason' : undefined}
              >
                {t('common:ACTIONS.DELETE')}
              </Button>
            )}
            {canDelete && deleteReason && (
              <span id="field-delete-reason" className="text-xs text-text-secondary">
                {deleteReason}
              </span>
            )}
          </div>
          <div className="flex gap-2">
            <Button variant="ghost" onPress={onClose}>
              {t('common:ACTIONS.CLOSE')}
            </Button>
            {canEdit && (
              <Button
                variant="primary"
                onPress={save}
                isDisabled={!changed || !displayName.trim() || update.isPending}
              >
                {update.isPending ? t('COMMON.SAVING') : t('common:ACTIONS.SAVE')}
              </Button>
            )}
          </div>
        </div>
      )}
    </Dialog>
  );
}
