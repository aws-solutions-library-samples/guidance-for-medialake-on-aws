/**
 * LinkEdgeFields — an input per editable field the chosen contract declares on its edges
 *: a depiction's scope as a select over its closed
 * vocabulary, its period as two dates, a note as text.
 *
 * Until the relationship-type catalog carried `edgeFields`, the link dialog could set
 * nothing on an edge, so a hand-made depiction had no scope and no period — the map
 * legend and the timeline that read them showed it uncategorised and undated. The fields a
 * pair stamps (`depictionType`) and system-defined ones are never offered: the platform
 * writes those.
 *
 * Controlled: the dialog owns the draft and turns it into `metadata` with
 * `edgeMetadataFromDraft`, which is where a value the server would refuse is caught.
 */

import { useId } from 'react';
import { Checkbox, Input, Select, SelectItem } from '@/config/design-system';
import { useI18n } from '@/i18n';
import type { RelationshipEdgeField } from '../api';
import { edgeValueLabel } from '../view-renderer/linking/linkedRows';
import { controlFor, type EdgeFieldDraft, type EdgeFieldError } from './linkEdgeFieldsModel';

/** The select's "nothing chosen" item — a key no slug-shaped vocabulary value takes. */
const NOT_SET = '__not_set__';

interface LinkEdgeFieldsProps {
  fields: readonly RelationshipEdgeField[];
  draft: EdgeFieldDraft;
  errors: Record<string, EdgeFieldError>;
  onChange: (name: string, value: string | boolean) => void;
}

export function LinkEdgeFields({ fields, draft, errors, onChange }: LinkEdgeFieldsProps) {
  const { t } = useI18n(['entities']);
  const headingId = useId();
  const hintId = useId();
  if (fields.length === 0) return null;

  return (
    <section
      aria-labelledby={headingId}
      aria-describedby={hintId}
      className="space-y-3"
      data-testid="link-edge-fields"
    >
      <div>
        <h3 id={headingId} className="text-sm font-semibold text-text">
          {t('LINK.DETAILS_TITLE')}
        </h3>
        <p id={hintId} className="text-xs text-text-secondary">
          {t('LINK.DETAILS_HINT')}
        </p>
      </div>
      {fields.map((field) => (
        <EdgeFieldInput
          key={field.name}
          field={field}
          value={draft[field.name]}
          error={errors[field.name]}
          onChange={(value) => onChange(field.name, value)}
        />
      ))}
    </section>
  );
}

interface EdgeFieldInputProps {
  field: RelationshipEdgeField;
  value: string | boolean | undefined;
  error: EdgeFieldError | undefined;
  onChange: (value: string | boolean) => void;
}

function EdgeFieldInput({ field, value, error, onChange }: EdgeFieldInputProps) {
  const { t } = useI18n(['entities']);
  const messageId = useId();
  const control = controlFor(field);

  if (control === 'select') {
    const items = [
      { id: NOT_SET, label: t('LINK.FIELD_NOT_SET') },
      ...(field.allowedValues ?? []).map((option) => ({
        id: option,
        label: edgeValueLabel(t, field.name, option),
      })),
    ];
    const selected = typeof value === 'string' && value !== '' ? value : NOT_SET;
    return (
      <Select
        label={field.displayName}
        items={items}
        selectedKey={selected}
        onSelectionChange={(key) => onChange(key === NOT_SET || key === null ? '' : String(key))}
        data-testid={`link-edge-field-${field.name}`}
      >
        {(item: { id: string; label: string }) => (
          <SelectItem id={item.id}>{item.label}</SelectItem>
        )}
      </Select>
    );
  }

  if (control === 'boolean') {
    return (
      <Checkbox
        isSelected={value === true}
        onChange={(selected) => onChange(selected)}
        data-testid={`link-edge-field-${field.name}`}
      >
        {field.displayName}
      </Checkbox>
    );
  }

  const text = typeof value === 'string' ? value : '';
  const message =
    error === 'date'
      ? t('LINK.DATE_INVALID')
      : error === 'number'
        ? t('LINK.NUMBER_INVALID')
        : control === 'date'
          ? t('LINK.DATE_HINT')
          : null;
  return (
    <div>
      <Input
        label={field.displayName}
        value={text}
        onChange={(next) => onChange(next)}
        isInvalid={error !== undefined}
        placeholder={control === 'date' ? 'YYYY-MM-DD' : undefined}
        inputMode={control === 'number' ? 'decimal' : undefined}
        aria-describedby={message ? messageId : undefined}
        data-testid={`link-edge-field-${field.name}`}
      />
      {message ? (
        <p
          id={messageId}
          className={error ? 'mt-1 text-xs text-danger' : 'mt-1 text-xs text-text-secondary'}
        >
          {message}
        </p>
      ) : null}
    </div>
  );
}
