/**
 * TriggerForm
 *
 * Generated from the selected pipeline's `triggerForm[]` declaration:
 * text → Input, select → Select, multiselect → CheckboxGroup (an array
 * value), number → Input[type=number], json/textarea → TextArea,
 * boolean → Switch. Pre-fills defaultValue, validates required fields on
 * submit with inline i18n error text, and emits `onSubmit(values)`.
 */

import { useMemo, useState } from 'react';
import {
  Button,
  Checkbox,
  CheckboxGroup,
  Input,
  Select,
  SelectItem,
  Switch,
  TextArea,
} from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import type { TriggerFormField } from '../types';

export interface TriggerFormProps {
  fields: TriggerFormField[];
  /** Launch button pending state. */
  isSubmitting?: boolean;
  onSubmit: (values: Record<string, unknown>) => void;
  onBack?: () => void;
}

/** Build the initial value map from defaults. */
function initialValues(fields: TriggerFormField[]): Record<string, unknown> {
  const values: Record<string, unknown> = {};
  for (const field of fields) {
    // The wire declaration spells it `default`; reading only `defaultValue` left every
    // field blank on the canvas (the server still applied the defaults at launch).
    const preset = field.default !== undefined ? field.default : field.defaultValue;
    if (preset !== undefined) {
      values[field.name] = preset;
    } else if (field.type === 'boolean') {
      values[field.name] = false;
    }
  }
  return values;
}

/** A value is missing when undefined, null, an empty/whitespace string or an empty list. */
function isMissing(value: unknown): boolean {
  return (
    value === undefined ||
    value === null ||
    (typeof value === 'string' && value.trim() === '') ||
    (Array.isArray(value) && value.length === 0)
  );
}

/** A multiselect value as the string array the CheckboxGroup edits. */
function asStringArray(value: unknown): string[] {
  if (Array.isArray(value)) return value.filter((v): v is string => typeof v === 'string');
  if (typeof value === 'string' && value) return [value];
  return [];
}

export function TriggerForm({ fields, isSubmitting = false, onSubmit, onBack }: TriggerFormProps) {
  const { t } = useI18n(['assets', 'common']);
  const [values, setValues] = useState<Record<string, unknown>>(() => initialValues(fields));
  const [errors, setErrors] = useState<Record<string, string>>({});

  const setValue = (name: string, value: unknown) => {
    setValues((prev) => ({ ...prev, [name]: value }));
    setErrors((prev) => {
      if (!prev[name]) return prev;
      const next = { ...prev };
      delete next[name];
      return next;
    });
  };

  const handleSubmit = () => {
    const nextErrors: Record<string, string> = {};
    for (const field of fields) {
      // Booleans are always present (false counts as a value).
      if (field.required && field.type !== 'boolean' && isMissing(values[field.name])) {
        nextErrors[field.name] = t('BIN.TRIGGER_FORM.REQUIRED_FIELD');
      }
      if (field.type === 'json' && !isMissing(values[field.name])) {
        try {
          JSON.parse(String(values[field.name]));
        } catch {
          nextErrors[field.name] = t('BIN.TRIGGER_FORM.INVALID_JSON');
        }
      }
    }
    setErrors(nextErrors);
    if (Object.keys(nextErrors).length > 0) return;

    // Coerce number fields; parse JSON fields so the payload carries values.
    const output: Record<string, unknown> = {};
    for (const field of fields) {
      const raw = values[field.name];
      if (isMissing(raw)) continue;
      if (field.type === 'number') {
        output[field.name] = Number(raw);
      } else if (field.type === 'multiselect') {
        output[field.name] = asStringArray(raw);
      } else if (field.type === 'json') {
        output[field.name] = JSON.parse(String(raw));
      } else {
        output[field.name] = raw;
      }
    }
    onSubmit(output);
  };

  const selectItemsByField = useMemo(() => {
    const map: Record<string, { value: string; label: string }[]> = {};
    for (const field of fields) {
      if (field.type === 'select' || field.type === 'multiselect') {
        map[field.name] = field.options ?? [];
      }
    }
    return map;
  }, [fields]);

  return (
    <div className="space-y-4">
      <h4 className="text-[10px] uppercase tracking-wider font-medium text-text-secondary">
        {t('BIN.TRIGGER_FORM.TITLE')}
      </h4>

      {fields.length === 0 && (
        <p className="text-sm text-text-secondary">{t('BIN.TRIGGER_FORM.NO_FIELDS')}</p>
      )}

      {fields.map((field) => {
        const error = errors[field.name];
        const value = values[field.name];

        return (
          <div key={field.name} className="space-y-1">
            {field.type === 'text' && (
              <Input
                label={field.label}
                value={typeof value === 'string' ? value : value != null ? String(value) : ''}
                onChange={(v: string) => setValue(field.name, v)}
                isRequired={field.required}
              />
            )}

            {field.type === 'number' && (
              <Input
                label={field.label}
                type="number"
                inputMode="numeric"
                value={value != null ? String(value) : ''}
                onChange={(v: string) => setValue(field.name, v)}
                isRequired={field.required}
              />
            )}

            {field.type === 'select' && (
              <Select
                label={field.label}
                items={selectItemsByField[field.name] ?? []}
                selectedKey={typeof value === 'string' ? value : null}
                onSelectionChange={(key) => setValue(field.name, key)}
              >
                {(item) => (
                  <SelectItem key={item.value} id={item.value} textValue={item.label}>
                    {item.label}
                  </SelectItem>
                )}
              </Select>
            )}

            {field.type === 'multiselect' && (
              <CheckboxGroup
                label={field.label}
                // The primitive renders `label` as plain text, not a RAC <Label>, so the
                // group itself carries the name screen readers announce.
                aria-label={field.label}
                value={asStringArray(value)}
                onChange={(selected: string[]) => setValue(field.name, selected)}
                isRequired={field.required}
              >
                <div className="grid grid-cols-1 gap-1.5 mt-1 sm:grid-cols-2">
                  {(selectItemsByField[field.name] ?? []).map((option) => (
                    <Checkbox key={option.value} value={option.value}>
                      <span className="text-sm">{option.label}</span>
                    </Checkbox>
                  ))}
                </div>
              </CheckboxGroup>
            )}

            {(field.type === 'json' || field.type === 'textarea') && (
              <TextArea
                label={field.label}
                rows={4}
                value={
                  typeof value === 'string'
                    ? value
                    : value != null
                      ? JSON.stringify(value, null, 2)
                      : ''
                }
                onChange={(v: string) => setValue(field.name, v)}
                isRequired={field.required}
              />
            )}

            {field.type === 'boolean' && (
              <Switch
                isSelected={Boolean(value)}
                onChange={(isSelected: boolean) => setValue(field.name, isSelected)}
              >
                {field.label}
              </Switch>
            )}

            {field.description && !error && (
              <p className="text-xs text-text-secondary">{field.description}</p>
            )}
            {error && (
              <p className="text-xs text-status-error-text" role="alert">
                {error}
              </p>
            )}
          </div>
        );
      })}

      <div className="flex gap-2 pt-2">
        {onBack && (
          <Button variant="outline" onPress={onBack} isDisabled={isSubmitting}>
            {t('common:ACTIONS.BACK')}
          </Button>
        )}
        <Button
          variant="primary"
          className="flex-1"
          onPress={handleSubmit}
          isDisabled={isSubmitting}
        >
          {isSubmitting ? t('BIN.TRIGGER_FORM.LAUNCHING') : t('BIN.TRIGGER_FORM.LAUNCH')}
        </Button>
      </div>
    </div>
  );
}
