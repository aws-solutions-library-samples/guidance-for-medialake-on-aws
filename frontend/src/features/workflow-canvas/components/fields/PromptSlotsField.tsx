/**
 * Prompt variables for a pipeline node.
 *
 * The field type id stays `prompt_slots` (what every shipped manifest names); the
 * value is the node's `variables` map, name → `{{…}}` expression. Rows come from the
 * bound prompt's declared variables, resolved through the same binding check the
 * pipelines save runs (PIPE_018–020), so an unknown or missing-required name is
 * flagged here first. Variables the node supplies itself (`supplied_variables`) are
 * shown as such and never asked for. The node's model travels with the check so the
 * fit verdict is reported for this binding.
 */

import { useCallback, useMemo } from 'react';
import { Trash2 } from 'lucide-react';
import { Badge, Button, Input, Label, Spinner } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { useValidateBindings } from '@/features/prompts/api';
import type { ModelRef, PromptVariable } from '@/features/prompts/types';
import { readPromptRef } from './PromptReferenceField';

export interface PromptSlotsFieldProps {
  label: string;
  description?: string;
  /** Current `variables` value — an object, or anything else while it is unusable. */
  value: unknown;
  onChange: (value: Record<string, string>) => void;
  /** The whole node configuration, to read the sibling `prompt` reference and `model`. */
  allValues: Record<string, unknown>;
  /** Name of the sibling field carrying the prompt reference (default `prompt`). */
  promptFieldName?: string;
  /** Variables the node fills itself (manifest `supplied_variables`). */
  suppliedVariables?: string[];
  required?: boolean;
  disabled?: boolean;
  error?: string;
  showError?: boolean;
  labelId?: string;
  descriptionId?: string;
  errorId?: string;
}

function toMap(value: unknown): Record<string, string> {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return {};
  const out: Record<string, string> = {};
  for (const [key, raw] of Object.entries(value as Record<string, unknown>)) {
    out[key] = typeof raw === 'string' ? raw : JSON.stringify(raw);
  }
  return out;
}

/** The node's model as the binding check takes it (alias or provider model). */
function modelRefOf(value: unknown): ModelRef | null {
  if (!value || typeof value !== 'object') return null;
  const v = value as Record<string, unknown>;
  if (typeof v.aliasId === 'string') return { alias: v.aliasId };
  if (typeof v.providerModelId === 'string')
    return {
      modelId: v.providerModelId,
      providerId: typeof v.providerId === 'string' ? v.providerId : null,
    };
  return null;
}

function defaultText(variable: PromptVariable): string | undefined {
  if (variable.default === undefined || variable.default === null) return undefined;
  return typeof variable.default === 'string' ? variable.default : JSON.stringify(variable.default);
}

export function PromptSlotsField({
  label,
  description,
  value,
  onChange,
  allValues,
  promptFieldName = 'prompt',
  suppliedVariables = [],
  required,
  disabled,
  error,
  showError,
  labelId,
  descriptionId,
  errorId,
}: PromptSlotsFieldProps) {
  const { t } = useI18n('workflows');
  const ref = readPromptRef(allValues[promptFieldName]);
  const current = useMemo(() => toMap(value), [value]);
  const supplied = useMemo(() => new Set(suppliedVariables), [suppliedVariables]);
  const names = useMemo(
    () => [...new Set([...Object.keys(current), ...suppliedVariables])],
    [current, suppliedVariables]
  );
  const model = modelRefOf(allValues.model);

  const { data, isLoading, isError } = useValidateBindings(
    ref.promptId,
    names,
    ref.promptId
      ? {
          ...(ref.version ? { version: ref.version } : {}),
          ...(ref.label ? { label: ref.label } : {}),
          ...(ref.range ? { range: ref.range } : {}),
        }
      : undefined,
    model
  );

  const setVariable = useCallback(
    (name: string, next: string) => {
      const map = { ...current };
      if (next === '') delete map[name];
      else map[name] = next;
      onChange(map);
    },
    [current, onChange]
  );
  const removeVariable = useCallback(
    (name: string) => {
      const map = { ...current };
      delete map[name];
      onChange(map);
    },
    [current, onChange]
  );

  const declared = data?.variables ?? [];
  const unknown = (data?.unknownVariables ?? []).filter((name) => !supplied.has(name));
  const missing = new Set(data?.missingRequiredVariables ?? []);

  return (
    <div className="flex flex-col gap-1">
      <Label id={labelId} className="text-sm font-medium text-[var(--color-text)]">
        {label}
        {required && <span className="text-danger ml-1">*</span>}
      </Label>
      {description && (
        <p id={descriptionId} className="text-xs text-[var(--color-text-secondary)]">
          {description}
        </p>
      )}

      <div className="flex flex-col gap-2 rounded-lg border border-[var(--surface-border)] p-2">
        {ref.inline && (
          <p className="text-xs text-[var(--color-text-secondary)]">
            {t('FORM.PROMPT_VARIABLES_INLINE')}
          </p>
        )}
        {!ref.promptId && !ref.inline && (
          <p className="text-xs text-[var(--color-text-secondary)]">
            {t('FORM.PROMPT_SLOTS_PICK_PROMPT')}
          </p>
        )}
        {ref.promptId && isLoading && <Spinner size="sm" />}
        {ref.promptId && isError && (
          <p className="text-xs text-danger">{t('FORM.PROMPT_SLOTS_UNAVAILABLE')}</p>
        )}

        {data && data.resolvedAgainst === 'draft' && (
          <p className="text-xs text-[var(--color-text-secondary)]">
            {t('FORM.PROMPT_SLOTS_DRAFT')}
          </p>
        )}
        {data &&
          !data.valid &&
          data.missingRequiredVariables.length === 0 &&
          data.unknownVariables.length === 0 && (
            <p className="text-xs text-danger">{t('FORM.PROMPT_FIT_CANNOT_RUN')}</p>
          )}

        {data && declared.length === 0 && unknown.length === 0 && (
          <p className="text-xs text-[var(--color-text-secondary)]">
            {t('FORM.PROMPT_SLOTS_NONE')}
          </p>
        )}

        {declared.map((variable) => {
          const isSupplied = supplied.has(variable.name);
          const isRequired = Boolean(variable.required) && variable.default === undefined;
          const isMissing = missing.has(variable.name);
          const fallback = defaultText(variable);
          return (
            <div key={variable.name} className="flex flex-col gap-1">
              <div className="flex items-center gap-2">
                <code className="text-xs font-medium text-[var(--color-text)]">
                  {variable.name}
                </code>
                <Badge variant="default">{variable.type}</Badge>
                {variable.purpose && <Badge variant="default">{variable.purpose}</Badge>}
                {isRequired && (
                  <Badge variant={isMissing ? 'danger' : 'default'}>{t('FORM.REQUIRED')}</Badge>
                )}
                {isSupplied && (
                  <Badge variant="success">{t('FORM.PROMPT_SLOTS_SUPPLIED_BY_NODE')}</Badge>
                )}
              </div>
              {variable.description && (
                <p className="text-xs text-[var(--color-text-secondary)]">{variable.description}</p>
              )}
              {!isSupplied && (
                <Input
                  aria-label={variable.name}
                  aria-invalid={isMissing || undefined}
                  value={current[variable.name] ?? ''}
                  onChange={(next) => setVariable(variable.name, next)}
                  placeholder={
                    fallback !== undefined
                      ? t('FORM.PROMPT_SLOTS_DEFAULT', { value: fallback })
                      : '{{nodes.<alias>.output.<field>}}'
                  }
                  disabled={disabled}
                />
              )}
            </div>
          );
        })}

        {unknown.map((name) => (
          <div key={name} className="flex items-start gap-2">
            <div className="flex flex-1 flex-col gap-1">
              <div className="flex items-center gap-2">
                <code className="text-xs font-medium text-[var(--color-text)]">{name}</code>
                <Badge variant="warning">{t('FORM.PROMPT_SLOTS_UNKNOWN')}</Badge>
              </div>
              <Input
                aria-label={name}
                value={current[name] ?? ''}
                onChange={(next) => setVariable(name, next)}
                disabled={disabled}
              />
            </div>
            <Button
              variant="ghost"
              size="sm"
              aria-label={t('FORM.PROMPT_SLOTS_REMOVE', { name })}
              onPress={() => removeVariable(name)}
              isDisabled={disabled}
            >
              <Trash2 className="h-4 w-4" aria-hidden="true" />
            </Button>
          </div>
        ))}
      </div>
      {showError && error && (
        <p id={errorId} className="text-xs text-danger">
          {error}
        </p>
      )}
    </div>
  );
}

export default PromptSlotsField;
