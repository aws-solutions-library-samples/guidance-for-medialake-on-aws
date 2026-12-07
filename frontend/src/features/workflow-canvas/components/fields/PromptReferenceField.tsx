/**
 * PromptReferenceField — picker for a node's `prompt_reference` field.
 *
 * Lists the tenant's prompts from the Prompt Service, shows their friendly names,
 * and stores the stable reference the Models Service forwards to the Prompt Service
 * for compilation (`{ promptId, alias }`) — never the prompt name. A second select
 * pins the published alias (defaulting to "production").
 */

import { useMemo } from 'react';
import { Select, SelectItem, Spinner } from '@/shared/components/ui/primitives';
import { Label } from '@/config/design-system';
import { useI18n } from '@/i18n';
import { usePrompts } from '@/features/prompts/api';
import type { Prompt } from '@/features/prompts/types';

/** Alias every published prompt is expected to expose; used as the default. */
const DEFAULT_ALIAS = 'production';

export interface PromptReferenceFieldProps {
  label: string;
  description?: string;
  required?: boolean;
  value: unknown;
  onChange: (value: unknown) => void;
  error?: string;
  showError?: boolean;
}

interface PromptRefValue {
  promptId?: string;
  alias?: string;
}

/** Normalize a stored value into the `{ promptId, alias }` reference shape. */
function readValue(value: unknown): PromptRefValue {
  if (!value || typeof value !== 'object') return {};
  const v = value as Record<string, unknown>;
  return {
    promptId: typeof v.promptId === 'string' && v.promptId ? v.promptId : undefined,
    alias: typeof v.alias === 'string' && v.alias ? v.alias : undefined,
  };
}

/** Pick a sensible default alias for a freshly selected prompt. */
function defaultAliasFor(prompt: Prompt | undefined): string | undefined {
  const keys = Object.keys(prompt?.aliases ?? {});
  if (keys.length === 0) return undefined;
  return keys.includes(DEFAULT_ALIAS) ? DEFAULT_ALIAS : keys[0];
}

export function PromptReferenceField({
  label,
  description,
  required,
  value,
  onChange,
  error,
  showError,
}: PromptReferenceFieldProps) {
  const { t } = useI18n('workflows');
  // Only active prompts are pickable: an archived prompt would compile-404 at
  // run time, and a draft-status prompt has no published version to alias.
  const { data: prompts = [], isLoading, isError } = usePrompts({ status: 'active' });

  const current = readValue(value);
  // Match on EITHER identifier: a workflow may bind a prompt by its ULID or by its
  // slug (`{"promptId": "image-topic-summary"}` — what the shipped templates do, and
  // what the Prompt Service resolves at compile). Matching only the ULID left the
  // picker blank for every slug-bound node, so the author could not see which prompt
  // was bound. The STORED value is never rewritten here — only an explicit
  // selection changes it — so opening the panel cannot silently convert a slug
  // binding into a ULID one.
  const selectedPrompt = useMemo(
    () => prompts.find((p) => p.promptId === current.promptId || p.slug === current.promptId),
    [prompts, current.promptId]
  );
  const aliasKeys = useMemo(() => Object.keys(selectedPrompt?.aliases ?? {}), [selectedPrompt]);

  return (
    <div className="flex flex-col gap-1">
      <Label className="text-sm font-medium text-[var(--color-text)]">
        {label}
        {required && <span className="text-danger ml-1">*</span>}
      </Label>

      {isLoading ? (
        <div className="flex items-center gap-2 py-2">
          <Spinner size="sm" />
          <span className="text-sm text-text-secondary">{t('LABELS.LOADING')}</span>
        </div>
      ) : isError ? (
        <p className="text-xs text-danger">{t('FORM.ASYNC_OPTIONS_ERROR')}</p>
      ) : (
        <div className="flex flex-col gap-2">
          <Select
            aria-label={label}
            items={prompts.map((p) => ({ id: p.promptId, name: p.name }))}
            selectedKey={selectedPrompt?.promptId ?? current.promptId ?? null}
            onSelectionChange={(key) => {
              const next = prompts.find((p) => p.promptId === String(key));
              if (!next) return;
              onChange({ promptId: next.promptId, alias: defaultAliasFor(next) ?? DEFAULT_ALIAS });
            }}
          >
            {(item) => <SelectItem id={item.id}>{item.name}</SelectItem>}
          </Select>

          {current.promptId && aliasKeys.length > 0 && (
            <Select
              label={t('FORM.PROMPT_ALIAS')}
              items={aliasKeys.map((a) => ({ id: a, name: a }))}
              selectedKey={current.alias ?? null}
              onSelectionChange={(key) =>
                onChange({ promptId: current.promptId, alias: String(key) })
              }
            >
              {(item) => <SelectItem id={item.id}>{item.name}</SelectItem>}
            </Select>
          )}
        </div>
      )}

      {description && <p className="text-xs text-[var(--color-text-secondary)]">{description}</p>}
      {showError && error && <p className="text-xs text-danger">{error}</p>}
    </div>
  );
}

export default PromptReferenceField;
