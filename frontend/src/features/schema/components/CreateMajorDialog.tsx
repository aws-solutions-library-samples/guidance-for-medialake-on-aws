/**
 * Draft a new major by choosing which fields it references, and under what names.
 *
 * **The name is per-reference, not per-field**. One field may appear under different
 * names in different blocks, because the name is the JSON property, the mapping path segment
 * and the query key — all of which are per-block facts. So the dialog asks for a name
 * alongside each field rather than reusing the field's display name.
 *
 * The major NUMBER is not asked for: it is derived server-side as `latestMajor + 1`. A
 * caller-chosen major would let two drafts claim one number, and the major is what a mount
 * pins — so the collision would surface as a mount resolving to the wrong field set.
 */

import { useMemo, useState } from 'react';
import { Trash2 } from 'lucide-react';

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

import { useSchemaFieldsInfinite } from '../api';
import type { SchemaField } from '../types';

interface DraftReference {
  fieldId: string;
  name: string;
  required: boolean;
  /**
   * An enum member's vocabulary on THIS block, comma-separated as typed. Sent as the
   * member's `tightenings.enum`; empty leaves the catalog field's own vocabulary.
   */
  allowedValues: string;
}

/** The typed vocabulary as a list: trimmed, empties dropped, order kept. */
function parseValues(raw: string): string[] {
  return raw
    .split(',')
    .map((value) => value.trim())
    .filter(Boolean);
}

interface CreateMajorDialogProps {
  isOpen: boolean;
  onClose: () => void;
  onSubmit: (input: {
    fields: Array<{
      fieldId: string;
      name: string;
      required?: boolean;
      tightenings?: Record<string, unknown>;
    }>;
  }) => void;
  isPending: boolean;
  nextMajor: number;
}

/** `camelCase` — the wire property name a document will actually carry. */
const NAME_PATTERN = /^[a-z][a-zA-Z0-9]*$/;

/** Suggest a wire name from a display name so the common case needs no typing. */
function suggestName(displayName: string, fallback: string): string {
  const words = displayName
    .trim()
    .split(/[^a-zA-Z0-9]+/)
    .filter(Boolean);
  if (words.length === 0) return fallback;
  const [first, ...rest] = words;
  return (
    first.toLowerCase() + rest.map((w) => w[0].toUpperCase() + w.slice(1).toLowerCase()).join('')
  );
}

export function CreateMajorDialog({
  isOpen,
  onClose,
  onSubmit,
  isPending,
  nextMajor,
}: CreateMajorDialogProps) {
  const { t } = useI18n(['schema', 'common']);
  const [references, setReferences] = useState<DraftReference[]>([]);
  const [pendingFieldId, setPendingFieldId] = useState<string | null>(null);

  // The catalog is loaded once for the picker. Only the first page is offered: a block with
  // more than 50 candidate fields is not a case this dialog is trying to serve, and silently
  // truncating a searchable list would be worse than a visible first page.
  const fieldsQuery = useSchemaFieldsInfinite({ pageSize: 200 });
  const fields = useMemo<SchemaField[]>(
    () => fieldsQuery.data?.pages.flatMap((page) => page.data.items) ?? [],
    [fieldsQuery.data]
  );
  const fieldsById = useMemo(
    () => new Map(fields.map((field) => [field.fieldId, field])),
    [fields]
  );

  const available = useMemo(
    () => fields.filter((field) => !references.some((r) => r.fieldId === field.fieldId)),
    [fields, references]
  );

  const pickerItems = useMemo(
    () =>
      available.map((field) => ({
        id: field.fieldId,
        label: `${field.displayName || field.fieldId} · ${field.type}`,
      })),
    [available]
  );

  const addReference = (fieldId: string) => {
    const field = fieldsById.get(fieldId);
    if (!field) return;
    setReferences((prev) => [
      ...prev,
      {
        fieldId,
        name: suggestName(field.displayName, 'field'),
        required: false,
        allowedValues: '',
      },
    ]);
    setPendingFieldId(null);
  };

  const updateReference = (fieldId: string, patch: Partial<DraftReference>) => {
    setReferences((prev) => prev.map((r) => (r.fieldId === fieldId ? { ...r, ...patch } : r)));
  };

  const removeReference = (fieldId: string) => {
    setReferences((prev) => prev.filter((r) => r.fieldId !== fieldId));
  };

  const namesValid = references.every((r) => NAME_PATTERN.test(r.name));
  const namesUnique = new Set(references.map((r) => r.name)).size === references.length;
  const vocabulariesUnique = references.every((r) => {
    const values = parseValues(r.allowedValues);
    return new Set(values).size === values.length;
  });
  const isValid = references.length > 0 && namesValid && namesUnique && vocabulariesUnique;

  const handleClose = () => {
    setReferences([]);
    setPendingFieldId(null);
    onClose();
  };

  const handleSubmit = () => {
    if (!isValid) return;
    onSubmit({
      fields: references.map((r) => {
        const values = parseValues(r.allowedValues);
        return {
          fieldId: r.fieldId,
          name: r.name,
          required: r.required,
          // The Schema Service checks at publish that this narrows the field's own
          // vocabulary (a closed field) or defines one (an open field).
          ...(values.length > 0 ? { tightenings: { enum: values } } : {}),
        };
      }),
    });
  };

  return (
    <Dialog
      isOpen={isOpen}
      onClose={handleClose}
      size="xl"
      aria-label={t('MAJORS.CREATE_TITLE', { major: nextMajor })}
    >
      <h2 className="text-lg font-semibold text-text">
        {t('MAJORS.CREATE_TITLE', { major: nextMajor })}
      </h2>
      <p className="mt-1 text-sm text-text-secondary">{t('MAJORS.CREATE_DESC')}</p>

      <div className="mt-4 space-y-4">
        <Select
          label={t('MAJORS.ADD_FIELD')}
          items={pickerItems}
          selectedKey={pendingFieldId}
          onSelectionChange={ignoreCleared((key) => addReference(String(key)))}
          placeholder={t('MAJORS.ADD_FIELD_PLACEHOLDER')}
        >
          {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
        </Select>

        {references.length === 0 ? (
          <p className="rounded-lg border border-dashed border-border px-3 py-6 text-center text-sm text-text-secondary">
            {t('MAJORS.NO_REFERENCES')}
          </p>
        ) : (
          <ul className="space-y-2">
            {references.map((reference) => {
              const field = fieldsById.get(reference.fieldId);
              const nameInvalid = !NAME_PATTERN.test(reference.name);
              return (
                <li
                  key={reference.fieldId}
                  className="flex items-start gap-3 rounded-lg border border-border px-3 py-2"
                >
                  <div className="min-w-0 flex-1">
                    <p className="truncate text-sm font-medium text-text">
                      {field?.displayName || reference.fieldId}
                    </p>
                    <p className="truncate font-mono text-[11px] text-text-secondary">
                      {field?.type} · {reference.fieldId}
                    </p>
                  </div>
                  <div className="w-48">
                    <Input
                      aria-label={t('MAJORS.REFERENCE_NAME')}
                      placeholder={t('MAJORS.REFERENCE_NAME')}
                      value={reference.name}
                      onChange={(value) => updateReference(reference.fieldId, { name: value })}
                    />
                    {nameInvalid && (
                      <p className="mt-1 text-[11px] text-danger">{t('MAJORS.NAME_INVALID')}</p>
                    )}
                    {field?.type === 'enum' && (
                      <div className="mt-2">
                        <Input
                          aria-label={t('MAJORS.ALLOWED_VALUES')}
                          placeholder={t('MAJORS.ALLOWED_VALUES')}
                          value={reference.allowedValues}
                          onChange={(value) =>
                            updateReference(reference.fieldId, { allowedValues: value })
                          }
                        />
                        <p className="mt-1 text-[11px] text-text-secondary">
                          {t('MAJORS.ALLOWED_VALUES_HINT')}
                        </p>
                      </div>
                    )}
                  </div>
                  <div className="pt-2">
                    <Checkbox
                      isSelected={reference.required}
                      onChange={(value) => updateReference(reference.fieldId, { required: value })}
                    >
                      {t('MAJORS.REQUIRED')}
                    </Checkbox>
                  </div>
                  <Button
                    variant="ghost"
                    size="sm"
                    onPress={() => removeReference(reference.fieldId)}
                    aria-label={t('MAJORS.REMOVE_REFERENCE')}
                  >
                    <Trash2 className="h-4 w-4" />
                  </Button>
                </li>
              );
            })}
          </ul>
        )}

        {!namesUnique && <p className="text-xs text-danger">{t('MAJORS.NAMES_NOT_UNIQUE')}</p>}
        {!vocabulariesUnique && (
          <p className="text-xs text-danger">{t('MAJORS.VALUES_NOT_UNIQUE')}</p>
        )}
      </div>

      <div className="flex justify-end gap-2 pt-6">
        <Button variant="ghost" onPress={handleClose}>
          {t('common:ACTIONS.CANCEL')}
        </Button>
        <Button variant="primary" onPress={handleSubmit} isDisabled={!isValid || isPending}>
          {isPending ? t('COMMON.SAVING') : t('MAJORS.CREATE_SUBMIT')}
        </Button>
      </div>
    </Dialog>
  );
}
