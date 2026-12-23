/**
 * UsePromptDialog — "Use a prompt" in the chat.
 *
 * Opened from the composer's prompt button or the `/prompt` command. The user
 * searches the catalog, fills the newest version's variables (media pre-filled
 * from the assets already in the conversation), sees whether the assistant will
 * apply the prompt itself or run it on a model, and can force a Run on a chosen
 * model. Confirming sends a plain-text directive into the thread; the assistant's
 * `use_prompt` / `run_prompt` tools take it from there (a Run asks for approval).
 */
import { useMemo, useState } from 'react';
import { useI18n } from '@/i18n';
import {
  Button,
  ComboBox,
  ComboBoxItem,
  Dialog,
  Select,
  SelectItem,
  Spinner,
  Switch,
} from '@/shared/components/ui/primitives';
import { useDebouncedValue } from '@/hooks/useDebouncedValue';
import { useAssetBinItems } from '@/features/asset-bin/store/assetBinStore';
import { owningAssetId } from '@/shared/types/ref';
import { usePromptsInfinite, useVersion } from '@/features/prompts/api';
import { VariableInputs } from '@/features/prompts/components/playground/VariableInputs';
import { capabilityFor } from '@/features/prompts/components/editor/OutputSettingsSections';
import { useSelectable } from '@/features/ai/models/api/aliasHooks';
import type { Prompt, PromptVersion } from '@/features/prompts/types';
import {
  buildPromptDirective,
  decideDefaultMode,
  prefillMediaVariables,
  type ConversationAsset,
} from './promptCommand';

export interface UsePromptDialogProps {
  isOpen: boolean;
  /** Search words typed after `/prompt`, if any. */
  initialQuery?: string;
  onClose: () => void;
  /** Send the directive as the user's next message. */
  onSend: (text: string) => void;
}

export function UsePromptDialog({
  isOpen,
  initialQuery = '',
  onClose,
  onSend,
}: UsePromptDialogProps) {
  const { t } = useI18n(['chat']);
  const [query, setQuery] = useState(initialQuery);
  const debouncedQuery = useDebouncedValue(query.trim());
  const list = usePromptsInfinite({ q: debouncedQuery || undefined }, { pageSize: 25 });
  const prompts = useMemo(
    () => (list.data?.pages ?? []).flatMap((p) => p.data.items).filter((p) => !p.archived),
    [list.data]
  );
  const [selected, setSelected] = useState<Prompt | null>(null);
  const version = useVersion(selected?.promptId, selected?.latestVersion ?? undefined);

  return (
    <Dialog isOpen={isOpen} onClose={onClose} size="xl" aria-label={t('chat:PROMPT.TITLE')}>
      <div className="space-y-4" data-testid="use-prompt-dialog">
        <h2 className="text-lg font-semibold text-text">{t('chat:PROMPT.TITLE')}</h2>
        <p className="text-sm text-text-secondary">{t('chat:PROMPT.DESC')}</p>
        <ComboBox
          aria-label={t('chat:PROMPT.SEARCH')}
          items={prompts.map((p) => ({ id: p.promptId, name: p.name }))}
          inputValue={query || (selected?.name ?? '')}
          onInputChange={setQuery}
          selectedKey={selected?.promptId ?? null}
          onSelectionChange={(key) => {
            if (!key) return;
            const prompt = prompts.find((p) => p.promptId === String(key)) ?? null;
            setSelected(prompt);
            setQuery('');
          }}
          placeholder={t('chat:PROMPT.SEARCH')}
          menuTrigger="focus"
        >
          {(item) => <ComboBoxItem id={item.id}>{item.name}</ComboBoxItem>}
        </ComboBox>
        {list.isError && <p className="text-xs text-danger">{t('chat:PROMPT.SEARCH_FAILED')}</p>}
        {selected && !selected.latestVersion && (
          <p className="text-sm text-text-secondary">{t('chat:PROMPT.NO_VERSION')}</p>
        )}
        {selected?.latestVersion && version.isLoading && <Spinner size="sm" />}
        {selected && version.data && (
          <PromptForm
            key={version.data.promptId + version.data.version}
            prompt={selected}
            version={version.data}
            onCancel={onClose}
            onSend={onSend}
          />
        )}
        {!selected && (
          <div className="flex justify-end pt-2">
            <Button variant="ghost" onPress={onClose}>
              {t('chat:ACTIONS.CANCEL')}
            </Button>
          </div>
        )}
      </div>
    </Dialog>
  );
}

function conversationAssets(items: ReturnType<typeof useAssetBinItems>): ConversationAsset[] {
  const out: ConversationAsset[] = [];
  for (const item of items) {
    const assetId = owningAssetId(item.ref);
    if (!assetId) continue;
    out.push({ assetId, title: item.display.name, type: item.display.type });
  }
  return out;
}

function PromptForm({
  prompt,
  version,
  onCancel,
  onSend,
}: {
  prompt: Prompt;
  version: PromptVersion;
  onCancel: () => void;
  onSend: (text: string) => void;
}) {
  const { t } = useI18n(['chat']);
  const binItems = useAssetBinItems();
  const [values, setValues] = useState<Record<string, unknown>>(() =>
    prefillMediaVariables(version.variables, conversationAssets(binItems))
  );
  const decision = decideDefaultMode(version, values);
  const [forceRun, setForceRun] = useState(false);
  const mode = decision.mode === 'run' || forceRun ? 'run' : 'apply';

  const { data: selectable } = useSelectable(capabilityFor(version.produces, version.promptType), {
    enabled: mode === 'run',
  });
  const models = useMemo(() => {
    const out: { id: string; label: string }[] = [];
    for (const item of selectable ?? []) {
      if (item.kind === 'alias') out.push({ id: item.aliasId, label: item.displayName });
      else if (!item.unsupportedReason && !item.accessRequired)
        out.push({ id: item.providerModelId, label: item.displayName });
    }
    return out;
  }, [selectable]);
  const [model, setModel] = useState<string | null>(null);

  const missing = version.variables.filter(
    (v) => v.required && (values[v.name] === undefined || values[v.name] === '')
  );

  return (
    <div className="space-y-4" data-testid="use-prompt-form">
      <VariableInputs variables={version.variables} values={values} onChange={setValues} />
      <div
        className="rounded-lg border border-border bg-surface-elevated-bg p-3 text-sm"
        data-testid="use-prompt-mode"
      >
        <p className="font-medium text-text">
          {mode === 'apply' ? t('chat:PROMPT.MODE_APPLY') : t('chat:PROMPT.MODE_RUN')}
        </p>
        {decision.mode === 'run' && decision.reason && (
          <p className="text-xs text-text-secondary">
            {t(`chat:PROMPT.RUN_REASON.${decision.reason.toUpperCase()}`)}
          </p>
        )}
        <div className="mt-2 flex flex-col gap-2">
          <Switch
            isSelected={mode === 'run'}
            isDisabled={decision.mode === 'run'}
            onChange={setForceRun}
          >
            {t('chat:PROMPT.FORCE_RUN')}
          </Switch>
          {mode === 'run' && (
            <Select
              label={t('chat:PROMPT.MODEL')}
              items={models}
              selectedKey={model}
              onSelectionChange={setModel}
              placeholder={t('chat:PROMPT.MODEL_DEFAULT')}
            >
              {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
            </Select>
          )}
        </div>
      </div>
      <div className="flex items-center justify-end gap-2 pt-2">
        {missing.length > 0 && (
          <span className="mr-auto text-xs text-text-secondary">
            {t('chat:PROMPT.MISSING', { names: missing.map((v) => v.name).join(', ') })}
          </span>
        )}
        <Button variant="ghost" onPress={onCancel}>
          {t('chat:ACTIONS.CANCEL')}
        </Button>
        <Button
          variant="primary"
          isDisabled={missing.length > 0}
          onPress={() =>
            onSend(
              buildPromptDirective({
                slug: prompt.slug,
                version: version.version,
                mode,
                model: mode === 'run' ? model : null,
                variables: values,
              })
            )
          }
        >
          {mode === 'apply' ? t('chat:PROMPT.SEND_APPLY') : t('chat:PROMPT.SEND_RUN')}
        </Button>
      </div>
    </div>
  );
}
