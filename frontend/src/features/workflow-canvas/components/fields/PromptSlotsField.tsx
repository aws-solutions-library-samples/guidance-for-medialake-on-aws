/**
 * PromptSlotsField — a node's `slots` map, generated from the bound prompt's
 * declaration instead of typed from memory.
 *
 * A node that runs a prompt stores `{"prompt": {promptId, alias}, "slots": {name:
 * "{{path}}"}}`. Until now `slots` was a free-form key/value editor: the author had
 * to know the prompt's slot names by heart, and a typo on either side was not an
 * error anywhere — it degraded at execution to an empty render. This field reads
 * the sibling `prompt` reference, asks the Prompt Service for the declaration
 * (`POST /prompts/{ref}/bindings/validate`, the same check the pipelines save runs
 * server-side as PIPE_018–020), and renders one row per declared slot: name, type,
 * required marker, description, default. Slots the node fills itself (the
 * `imageSlot` the image nodes write) are shown as supplied. Keys present in the
 * value that the prompt does not declare are shown as errors with a remove action,
 * so the form and the server agree about what is wrong.
 *
 * Values are `{{path}}` expressions resolved by the node at execution and stay
 * free text; only the KEYS come from the prompt.
 */

import { useCallback, useMemo } from 'react';
import { Trash2 } from 'lucide-react';
import { Badge, Button, Input, Label, Spinner } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { useValidateBindings } from '@/features/prompts/api';
import type { PromptSlot } from '@/features/prompts/types';

export interface PromptSlotsFieldProps {
  label: string;
  description?: string;
  /** Current `slots` value — an object, or anything else while it is unusable. */
  value: unknown;
  onChange: (value: Record<string, string>) => void;
  /** The whole node configuration, to read the sibling `prompt` reference and `imageSlot`. */
  allValues: Record<string, unknown>;
  /** Name of the sibling field carrying the prompt reference (default `prompt`). */
  promptFieldName?: string;
  required?: boolean;
  disabled?: boolean;
  error?: string;
  showError?: boolean;
  labelId?: string;
  descriptionId?: string;
  errorId?: string;
}

interface PromptRefValue {
  promptId?: string;
  slug?: string;
  alias?: string;
}

function readRef(value: unknown): PromptRefValue {
  if (!value || typeof value !== 'object') return {};
  const v = value as Record<string, unknown>;
  const ref =
    (typeof v.promptId === 'string' && v.promptId) || (typeof v.slug === 'string' && v.slug);
  return {
    promptId: ref || undefined,
    alias: typeof v.alias === 'string' && v.alias ? v.alias : undefined,
  };
}

function toMap(value: unknown): Record<string, string> {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return {};
  const out: Record<string, string> = {};
  for (const [key, raw] of Object.entries(value as Record<string, unknown>)) {
    out[key] = typeof raw === 'string' ? raw : JSON.stringify(raw);
  }
  return out;
}

/** The slot the node writes itself when its config declares an `imageSlot`. */
function nodeSuppliedSlot(allValues: Record<string, unknown>): string | undefined {
  if (!('imageSlot' in allValues)) return undefined;
  const configured = allValues.imageSlot;
  return typeof configured === 'string' && configured.trim() ? configured.trim() : 'image_url';
}

function defaultText(slot: PromptSlot): string | undefined {
  if (slot.default === undefined || slot.default === null) return undefined;
  return typeof slot.default === 'string' ? slot.default : JSON.stringify(slot.default);
}

export function PromptSlotsField({
  label,
  description,
  value,
  onChange,
  allValues,
  promptFieldName = 'prompt',
  required,
  disabled,
  error,
  showError,
  labelId,
  descriptionId,
  errorId,
}: PromptSlotsFieldProps) {
  const { t } = useI18n('workflows');
  const ref = readRef(allValues[promptFieldName]);
  const current = useMemo(() => toMap(value), [value]);
  const supplied = nodeSuppliedSlot(allValues);
  const slotNames = useMemo(
    () => [...new Set([...Object.keys(current), ...(supplied ? [supplied] : [])])],
    [current, supplied]
  );

  const { data, isLoading, isError } = useValidateBindings(ref.promptId, slotNames, ref.alias);

  const setSlot = useCallback(
    (name: string, next: string) => {
      const map = { ...current };
      if (next === '') delete map[name];
      else map[name] = next;
      onChange(map);
    },
    [current, onChange]
  );
  const removeSlot = useCallback(
    (name: string) => {
      const map = { ...current };
      delete map[name];
      onChange(map);
    },
    [current, onChange]
  );

  const declared = data?.slots ?? [];
  const unknown = data?.unknownSlots ?? [];
  const missing = new Set(data?.missingRequiredSlots ?? []);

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
        {!ref.promptId && (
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

        {data && declared.length === 0 && unknown.length === 0 && (
          <p className="text-xs text-[var(--color-text-secondary)]">
            {t('FORM.PROMPT_SLOTS_NONE')}
          </p>
        )}

        {declared.map((slot) => {
          const isSupplied = supplied === slot.name;
          const isRequired = Boolean(slot.required) && slot.default === undefined;
          const isMissing = missing.has(slot.name);
          const fallback = defaultText(slot);
          return (
            <div key={slot.name} className="flex flex-col gap-1">
              <div className="flex items-center gap-2">
                <code className="text-xs font-medium text-[var(--color-text)]">{slot.name}</code>
                <Badge variant="default">{slot.type}</Badge>
                {isRequired && (
                  <Badge variant={isMissing ? 'danger' : 'default'}>{t('FORM.REQUIRED')}</Badge>
                )}
                {isSupplied && (
                  <Badge variant="success">{t('FORM.PROMPT_SLOTS_SUPPLIED_BY_NODE')}</Badge>
                )}
              </div>
              {slot.description && (
                <p className="text-xs text-[var(--color-text-secondary)]">{slot.description}</p>
              )}
              {!isSupplied && (
                <Input
                  aria-label={slot.name}
                  aria-invalid={isMissing || undefined}
                  value={current[slot.name] ?? ''}
                  onChange={(next) => setSlot(slot.name, next)}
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
            <div className="flex-1 flex flex-col gap-1">
              <div className="flex items-center gap-2">
                <code className="text-xs font-medium text-danger">{name}</code>
                <Badge variant="danger">{t('FORM.PROMPT_SLOTS_UNKNOWN')}</Badge>
              </div>
              <Input
                aria-label={name}
                value={current[name] ?? ''}
                onChange={() => undefined}
                disabled
              />
            </div>
            <Button
              variant="ghost"
              size="sm"
              aria-label={t('FORM.PROMPT_SLOTS_REMOVE', { name })}
              onPress={() => removeSlot(name)}
              isDisabled={disabled}
            >
              <Trash2 className="h-4 w-4" />
            </Button>
          </div>
        ))}
      </div>

      {showError && (
        <p id={errorId} className="text-xs text-danger">
          {error}
        </p>
      )}
    </div>
  );
}
