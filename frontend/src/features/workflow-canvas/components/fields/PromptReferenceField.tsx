/**
 * Prompt reference picker for a pipeline node.
 *
 * The stored value is `{promptId, range | label | version}` (the Prompt Service's
 * reference shape), or `{inline: {...}}` for a prompt the node carries itself. The
 * version picker defaults to the newest major's range ("Latest 2.x"), offers each
 * label and each exact version, and shows an update-available badge when the bound
 * reference no longer resolves to the newest version. The prompt id is written
 * exactly as the picker chose it; an existing slug binding is never rewritten.
 *
 * With the node's sibling `model` field: choosing a prompt pre-fills
 * the model and any matching settings from the version's recommendation, and the
 * fit verdict is re-asked whenever the model changes. An inline prompt offers
 * "Save as prompt", which creates a catalog prompt from it and rebinds the node.
 */

import { useEffect, useMemo, useRef, useState } from 'react';
import { useDebouncedValue } from '@/hooks/useDebouncedValue';
import {
  Badge,
  Button,
  ComboBox,
  ComboBoxItem,
  Label,
  Select,
  SelectItem,
  Spinner,
  TextArea,
} from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { toast } from '@/config/design-system';
import {
  useCreatePrompt,
  usePrompt,
  usePromptsInfinite,
  useValidateBindings,
} from '@/features/prompts/api';
import { promptServiceRef, useFit, type ModelReference } from '@/features/prompts/api/playground';
import type {
  ModelRef,
  Prompt,
  PromptContent,
  PromptReference,
  PromptSettings,
} from '@/features/prompts/types';

export interface PromptReferenceFieldProps {
  label: string;
  description?: string;
  required?: boolean;
  value: unknown;
  onChange: (value: unknown) => void;
  error?: string;
  showError?: boolean;
  /** The node's other parameter values; the `model` sibling drives the fit verdict. */
  allValues?: Record<string, unknown>;
  /** Set a sibling parameter (the recommended model and settings pre-fill). */
  onSetField?: (name: string, value: unknown) => void;
  /** The sibling model parameter's name; `model` for the shipped nodes. */
  modelFieldName?: string;
}

/** The canvas `model_reference` value, as `ModelReferenceField` writes it. */
type CanvasModelValue =
  | { kind: 'alias'; aliasId: string }
  | { kind: 'providerModel'; providerId: string; providerModelId: string };

export function readCanvasModel(value: unknown): CanvasModelValue | null {
  if (!value || typeof value !== 'object') return null;
  const v = value as Record<string, unknown>;
  if (v.kind === 'alias' && typeof v.aliasId === 'string' && v.aliasId)
    return { kind: 'alias', aliasId: v.aliasId };
  if (
    v.kind === 'providerModel' &&
    typeof v.providerId === 'string' &&
    typeof v.providerModelId === 'string' &&
    v.providerModelId
  )
    return { kind: 'providerModel', providerId: v.providerId, providerModelId: v.providerModelId };
  return null;
}

/** The Prompt Service's `ModelRef` for a canvas model value (binding validation). */
export function toPromptModelRef(model: CanvasModelValue | null): ModelRef | null {
  if (!model) return null;
  return model.kind === 'alias'
    ? { alias: model.aliasId }
    : { providerId: model.providerId, modelId: model.providerModelId };
}

/** The Models API reference for a canvas model value (the fit check). */
export function toModelReference(model: CanvasModelValue | null): ModelReference | null {
  if (!model) return null;
  return model.kind === 'alias'
    ? { aliasId: model.aliasId }
    : { providerId: model.providerId, providerModelId: model.providerModelId };
}

/** The canvas model value a recommendation names, or `null` when it names none. */
export function recommendedCanvasModel(
  model: ModelRef | null | undefined
): CanvasModelValue | null {
  if (!model) return null;
  if (model.alias) return { kind: 'alias', aliasId: model.alias };
  if (model.providerId && model.modelId)
    return { kind: 'providerModel', providerId: model.providerId, providerModelId: model.modelId };
  return null;
}

const snakeCase = (key: string) => key.replace(/[A-Z]/g, (c) => `_${c.toLowerCase()}`);

/**
 * Recommended settings that have a sibling parameter on this node, keyed by that
 * parameter. The shipped prompt nodes name them as the settings do (`maxTokens`,
 * `reasoningEffort`); a node that spells one snake_case (`max_tokens`) is matched
 * too. Only parameters the node already has are filled; a node without a
 * `temperature` parameter gets none.
 */
export function recommendedSettingPatches(
  settings: PromptSettings | undefined,
  allValues: Record<string, unknown>
): Record<string, unknown> {
  const out: Record<string, unknown> = {};
  const has = (name: string) => Object.prototype.hasOwnProperty.call(allValues, name);
  for (const [key, val] of Object.entries(settings ?? {})) {
    if (val === null || val === undefined || typeof val === 'object') continue;
    const name = has(key) ? key : has(snakeCase(key)) ? snakeCase(key) : null;
    if (name) out[name] = val;
  }
  return out;
}

interface PromptRefValue extends PromptReference {
  promptId?: string;
  inline?: Record<string, unknown>;
}

const INLINE = '__inline__';

export function readPromptRef(value: unknown): PromptRefValue {
  if (!value || typeof value !== 'object') return {};
  const v = value as Record<string, unknown>;
  if (v.inline && typeof v.inline === 'object')
    return { inline: v.inline as Record<string, unknown> };
  return {
    promptId: typeof v.promptId === 'string' && v.promptId ? v.promptId : undefined,
    range: typeof v.range === 'string' && v.range ? v.range : undefined,
    label: typeof v.label === 'string' && v.label ? v.label : undefined,
    version: typeof v.version === 'string' && v.version ? v.version : undefined,
  };
}

/** The newest major's caret range: the default a node binds to. */
export function defaultRangeFor(prompt: Prompt | undefined): string | undefined {
  const latest = prompt?.latestVersion;
  if (!latest) return undefined;
  return `^${latest.split('.')[0]}`;
}

function referenceKey(ref: PromptRefValue): string | null {
  if (ref.version) return `version:${ref.version}`;
  if (ref.label) return `label:${ref.label}`;
  if (ref.range) return `range:${ref.range}`;
  return null;
}

export function PromptReferenceField({
  label,
  description,
  required,
  value,
  onChange,
  error,
  showError,
  allValues,
  onSetField,
  modelFieldName = 'model',
}: PromptReferenceFieldProps) {
  const { t } = useI18n('workflows');
  const current = readPromptRef(value);
  const nodeModel = readCanvasModel(allValues?.[modelFieldName]);
  const [inlineText, setInlineText] = useState(() =>
    current.inline ? JSON.stringify(current.inline, null, 2) : ''
  );
  // A searchable, paginated picker instead of one unbounded list. The query
  // runs server-side; the bound prompt is read on its own so a slug or id outside the
  // first page still renders its name.
  const [query, setQuery] = useState('');
  const debouncedQuery = useDebouncedValue(query.trim());
  const list = usePromptsInfinite({ q: debouncedQuery || undefined }, { pageSize: 25 });
  const prompts = useMemo(() => (list.data?.pages ?? []).flatMap((p) => p.data.items), [list.data]);
  const isLoading = list.isLoading;
  const isError = list.isError;
  const { data: boundPrompt } = usePrompt(current.promptId ?? '', {
    enabled: Boolean(current.promptId),
  });

  const selectedPrompt = useMemo(
    () =>
      prompts.find((p) => p.promptId === current.promptId || p.slug === current.promptId) ??
      boundPrompt,
    [prompts, current.promptId, boundPrompt]
  );

  const referenceOptions = useMemo(() => {
    const out: { id: string; name: string }[] = [];
    if (!selectedPrompt) return out;
    const majors = Object.keys(selectedPrompt.latestByMajor ?? {}).sort(
      (a, b) => Number(b) - Number(a)
    );
    for (const major of majors)
      out.push({ id: `range:^${major}`, name: t('FORM.PROMPT_RANGE', { major }) });
    for (const [name, version] of Object.entries(selectedPrompt.labels ?? {})) {
      if (name !== 'latest')
        out.push({
          id: `label:${name}`,
          name: t('FORM.PROMPT_LABEL_OPTION', { label: name, version }),
        });
    }
    for (const version of Object.values(selectedPrompt.latestByMajor ?? {}))
      out.push({ id: `version:${version}`, name: t('FORM.PROMPT_VERSION_OPTION', { version }) });
    return out;
  }, [selectedPrompt, t]);

  // The update-available question: does the binding still resolve to the newest?
  const reference: PromptReference | undefined = current.promptId
    ? {
        ...(current.version ? { version: current.version } : {}),
        ...(current.label ? { label: current.label } : {}),
        ...(current.range ? { range: current.range } : {}),
      }
    : undefined;
  const { data: validation } = useValidateBindings(
    current.promptId,
    [],
    reference,
    toPromptModelRef(nodeModel)
  );
  // The verdict follows the node's model; the query key carries both sides.
  const fit = useFit(
    current.promptId ? promptServiceRef(current.promptId, reference, false, {}) : null,
    toModelReference(nodeModel)
  );

  const createPrompt = useCreatePrompt();
  const saveInlineAsPrompt = () => {
    const inline = current.inline;
    if (!inline) return;
    const body = typeof inline.body === 'string' ? inline.body : '';
    const name = String(inline.name ?? '').trim() || body.slice(0, 60).trim() || 'Inline prompt';
    const draft: Record<string, unknown> = { ...inline };
    delete draft.name;
    createPrompt.mutate(
      {
        name,
        promptType: inline.promptType === 'segmentation' ? 'segmentation' : 'standard',
        draft: draft as Partial<PromptContent>,
      },
      {
        onSuccess: (created) => {
          // The draft is not published yet, so there is no range to bind; the node
          // holds the id and the picker reports the prompt as unpublished.
          onChange({ promptId: created.promptId });
          toast.success(t('FORM.PROMPT_SAVED_AS', { name: created.name }));
        },
        onError: () => toast.error(t('FORM.PROMPT_SAVE_FAILED')),
      }
    );
  };

  const choosePrompt = (promptId: string) => {
    if (promptId === INLINE) {
      onChange({ inline: current.inline ?? { promptType: 'standard', body: '', variables: [] } });
      return;
    }
    const next = prompts.find((p) => p.promptId === promptId);
    if (!next) return;
    const range = defaultRangeFor(next);
    onChange({ promptId: next.promptId, ...(range ? { range } : {}) });
    // The recommendation lives on the resolved version, which the binding validation
    // below answers; the pre-fill runs when that answer arrives for this choice.
    prefillFor.current = next.promptId;
  };

  const prefillFor = useRef<string | null>(null);
  useEffect(() => {
    if (!onSetField || !validation || validation.promptId !== prefillFor.current) return;
    prefillFor.current = null;
    const recommended = validation.recommended;
    if (!recommended) return;
    const model = recommendedCanvasModel(recommended.model);
    if (model) onSetField(modelFieldName, model);
    for (const [field, val] of Object.entries(
      recommendedSettingPatches(recommended.settings, allValues ?? {})
    ))
      onSetField(field, val);
  }, [validation, onSetField, modelFieldName, allValues]);

  const chooseReference = (key: string) => {
    if (!current.promptId) return;
    const [kind, ...rest] = key.split(':');
    const val = rest.join(':');
    onChange({ promptId: current.promptId, [kind]: val });
  };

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
          <ComboBox
            aria-label={label}
            items={[
              ...prompts.filter((p) => !p.archived).map((p) => ({ id: p.promptId, name: p.name })),
              { id: INLINE, name: t('FORM.PROMPT_INLINE_OPTION') },
            ]}
            inputValue={
              query ||
              (current.inline ? t('FORM.PROMPT_INLINE_OPTION') : (selectedPrompt?.name ?? ''))
            }
            onInputChange={setQuery}
            selectedKey={
              current.inline ? INLINE : (selectedPrompt?.promptId ?? current.promptId ?? null)
            }
            onSelectionChange={(key) => {
              if (!key) return;
              choosePrompt(String(key));
              setQuery('');
            }}
            placeholder={t('FORM.PROMPT_SEARCH')}
            menuTrigger="focus"
          >
            {(item) => <ComboBoxItem id={item.id}>{item.name}</ComboBoxItem>}
          </ComboBox>
          {list.hasNextPage && (
            <Button
              size="sm"
              variant="ghost"
              onPress={() => list.fetchNextPage()}
              isDisabled={list.isFetchingNextPage}
            >
              {t('FORM.PROMPT_MORE')}
            </Button>
          )}

          {current.inline && (
            <div className="flex flex-col gap-1">
              <div className="flex items-center gap-2">
                <Badge variant="warning">{t('FORM.PROMPT_INLINE_BADGE')}</Badge>
                <span className="text-xs text-[var(--color-text-secondary)]">
                  {t('FORM.PROMPT_INLINE_HELP')}
                </span>
              </div>
              <TextArea
                aria-label={t('FORM.PROMPT_INLINE_OPTION')}
                rows={8}
                textAreaClassName="font-mono text-xs"
                value={inlineText}
                onChange={(text) => {
                  setInlineText(text);
                  try {
                    onChange({ inline: JSON.parse(text) });
                  } catch {
                    // Keep typing; the save validates.
                  }
                }}
              />
              <div>
                <Button
                  size="sm"
                  variant="secondary"
                  onPress={saveInlineAsPrompt}
                  isDisabled={createPrompt.isPending}
                  isPending={createPrompt.isPending}
                  data-testid="prompt-save-as"
                >
                  {t('FORM.PROMPT_SAVE_AS')}
                </Button>
              </div>
            </div>
          )}

          {current.promptId && referenceOptions.length > 0 && (
            <Select
              label={t('FORM.PROMPT_REFERENCE')}
              items={referenceOptions}
              selectedKey={referenceKey(current)}
              onSelectionChange={(key) => key && chooseReference(String(key))}
            >
              {(item) => <SelectItem id={item.id}>{item.name}</SelectItem>}
            </Select>
          )}
          {current.promptId && selectedPrompt && !selectedPrompt.latestVersion && (
            <p className="text-xs text-warning">{t('FORM.PROMPT_UNPUBLISHED')}</p>
          )}
          {current.promptId && nodeModel && fit.data && (
            <div className="flex items-center gap-2" data-testid="prompt-fit">
              <Badge
                variant={
                  fit.data.verdict === 'works'
                    ? 'success'
                    : fit.data.verdict === 'works_with_adaptations'
                      ? 'warning'
                      : 'danger'
                }
              >
                {t(`FORM.PROMPT_FIT_${fit.data.verdict.toUpperCase()}`)}
              </Badge>
              {fit.data.verdict !== 'works' && (fit.data.reason || fit.data.adaptations[0]) && (
                <span className="text-xs text-[var(--color-text-secondary)]">
                  {fit.data.reason ?? fit.data.adaptations[0]?.message}
                </span>
              )}
            </div>
          )}
          {validation?.updateAvailable && (
            <div className="flex items-center gap-2">
              <Badge variant="warning">{t('FORM.PROMPT_UPDATE_AVAILABLE')}</Badge>
              {selectedPrompt?.latestVersion && (
                <Button
                  size="sm"
                  variant="ghost"
                  onPress={() =>
                    chooseReference(`range:^${selectedPrompt.latestVersion!.split('.')[0]}`)
                  }
                >
                  {t('FORM.PROMPT_USE_LATEST', { version: selectedPrompt.latestVersion })}
                </Button>
              )}
            </div>
          )}
        </div>
      )}

      {description && <p className="text-xs text-[var(--color-text-secondary)]">{description}</p>}
      {showError && error && <p className="text-xs text-danger">{error}</p>}
    </div>
  );
}

export default PromptReferenceField;
