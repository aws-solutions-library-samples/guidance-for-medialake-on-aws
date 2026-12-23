/**
 * The playground: run the draft or a published version on a real model with
 * real media. Variables form, a model picker that shows each model's fit verdict,
 * the adaptations the fit will make, a cost estimate with the tenant's confirmation
 * threshold, Run (inline or queued), result panes (rendered prompt, answer or media,
 * usage with cache tokens), an IR toggle, recent runs, Compare and Save as asset.
 *
 * A run is a Prompt Run: the Models service authorizes it on `prompts:execute`
 * and the person's identity, so the author need not hold `models:invoke`.
 */

import { useMemo, useState } from 'react';
import { useQueries } from '@tanstack/react-query';
import { api, type ApiResponse } from '@/shared/api';
import { useI18n } from '@/i18n';
import {
  Button,
  Checkbox,
  Chip,
  Select,
  SelectItem,
  Spinner,
  Switch,
  toast,
} from '@/shared/components/ui/primitives';
import { useSelectable } from '@/features/ai/models/api/aliasHooks';
import { useTenantPolicy } from '@/features/config';
import type { CompileResult, PlaygroundRun, PromptContent, PromptReference } from '../../types';
import { capabilityFor } from '../editor/OutputSettingsSections';
import {
  promptServiceRef,
  useEstimate,
  useFit,
  useJob,
  useRunPrompt,
  useSaveGenerated,
  type FitResponse,
  type ModelReference,
} from '../../api/playground';
import { useCompileDraft, useCompilePrompt } from '../../api';
import { VariableInputs } from './VariableInputs';
import { ResultPane } from './ResultPane';

export interface PlaygroundProps {
  promptId: string;
  content: PromptContent;
  /** Run the draft (edit permission) or a published reference. */
  target: { draft: true } | { reference: PromptReference };
  /** Draft edits not yet saved: a run would test stale content. */
  dirty?: boolean;
}

interface ModelChoice {
  id: string;
  label: string;
  ref: ModelReference;
  providerId?: string;
}

const MAX_VERDICT_ROWS = 24;

const VERDICT_CLASSES: Record<FitResponse['verdict'], string> = {
  works: 'bg-status-success-bg text-status-success-text',
  works_with_adaptations: 'bg-status-warning-bg text-status-warning-text',
  cannot_run: 'bg-status-error-bg text-status-error-text',
};

export function Playground({ promptId, content, target, dirty }: PlaygroundProps) {
  const { t } = useI18n(['prompts', 'common']);
  const capability = capabilityFor(content.produces, content.promptType);
  const {
    data: selectable,
    isError: modelsFailed,
    isPending: modelsPending,
  } = useSelectable(capability);
  const { data: policy } = useTenantPolicy();

  const models: ModelChoice[] = useMemo(() => {
    const out: ModelChoice[] = [];
    for (const item of selectable ?? []) {
      if (item.kind === 'alias')
        out.push({
          id: `alias:${item.aliasId}`,
          label: item.displayName,
          ref: { aliasId: item.aliasId },
        });
      else if (!item.unsupportedReason && !item.accessRequired)
        out.push({
          id: `model:${item.providerId}:${item.providerModelId}`,
          label: item.displayName,
          ref: { providerId: item.providerId, providerModelId: item.providerModelId },
          providerId: item.providerId,
        });
    }
    return out;
  }, [selectable]);

  // Default to the recommended model when the catalog has it.
  const recommendedId = content.recommended?.model?.alias
    ? `alias:${content.recommended.model.alias}`
    : content.recommended?.model?.modelId
      ? `model:${content.recommended.model.providerId}:${content.recommended.model.modelId}`
      : null;
  // Until the author picks, the recommended model (or the first) is the choice.
  const [chosenModelId, setModelId] = useState<string | null>(null);
  const modelId =
    chosenModelId ?? models.find((m) => m.id === recommendedId)?.id ?? models[0]?.id ?? null;
  const model = models.find((m) => m.id === modelId) ?? null;

  const [variables, setVariables] = useState<Record<string, unknown>>({});
  const [runAsync, setRunAsync] = useState(content.promptType === 'segmentation');
  const [showIr, setShowIr] = useState(false);
  const [confirmed, setConfirmed] = useState(false);
  const [runs, setRuns] = useState<PlaygroundRun[]>([]);
  const [compareId, setCompareId] = useState<string | null>(null);

  const isDraft = 'draft' in target;
  const promptRef = model
    ? promptServiceRef(promptId, isDraft ? undefined : target.reference, isDraft, variables)
    : null;
  const fit = useFit(promptRef, model?.ref ?? null);
  // Every picker row shows its own verdict; bounded so a large catalog does
  // not fan out hundreds of compiles.
  const verdictQueries = useQueries({
    queries: models.slice(0, MAX_VERDICT_ROWS).map((choice) => ({
      queryKey: ['prompts', 'playground', 'fit', promptRef, choice.ref],
      queryFn: async () => {
        const response = await api.post<ApiResponse<FitResponse>>('models/fit', {
          prompt: promptRef,
          model: choice.ref,
        });
        return response.data;
      },
      enabled: Boolean(promptRef),
      staleTime: 60 * 1000,
      retry: false,
    })),
  });
  const verdictById = useMemo(() => {
    const out = new Map<string, FitResponse['verdict']>();
    models.slice(0, MAX_VERDICT_ROWS).forEach((choice, i) => {
      const verdict = verdictQueries[i]?.data?.verdict;
      if (verdict) out.set(choice.id, verdict);
    });
    return out;
  }, [models, verdictQueries]);
  // Only after the fit answered: asked in parallel, the estimate of a model that
  // cannot run (a not-ready alias) is a 410 the global error handler reports.
  const estimate = useEstimate(
    promptRef,
    model?.ref ?? null,
    fit.data !== undefined && fit.data.verdict !== 'cannot_run'
  );

  const compileDraft = useCompileDraft(promptId);
  const compilePublished = useCompilePrompt(promptId);
  const run = useRunPrompt();
  const save = useSaveGenerated();

  const threshold = policy?.costConfirmation.thresholdUsd ?? 1;
  const needsConfirmation =
    (policy?.costConfirmation.enabled ?? true) &&
    estimate.data?.cost.totalCost != null &&
    estimate.data.cost.totalCost >= threshold;

  const latestStored = runs[0];
  const job = useJob(
    latestStored?.status === 'queued' || latestStored?.status === 'running'
      ? latestStored.jobId
      : undefined
  );
  // A queued run's outcome is read from the job poll and folded in at render time; the
  // stored entry stays `queued`, so no effect has to write state back.
  const latest: PlaygroundRun | undefined = useMemo(() => {
    if (!latestStored) return undefined;
    const data = job.data;
    if (!data || !latestStored.jobId || data.jobId !== latestStored.jobId) return latestStored;
    const status = data.status;
    if (status === 'succeeded' || status === 'completed') {
      return {
        ...latestStored,
        status: 'succeeded',
        result: { ...(data.result ?? {}), mediaOutputs: data.mediaOutputs ?? undefined },
        usage: data.usage ?? undefined,
        cost: data.cost ?? undefined,
      };
    }
    if (status === 'failed' || status === 'cancelled') {
      return { ...latestStored, status: 'failed', error: data.error?.message };
    }
    return latestStored;
  }, [latestStored, job.data]);

  const handleRun = async () => {
    if (!model || !promptRef) return;
    const id = `${Date.now()}`;
    let compiled: CompileResult | undefined;
    try {
      compiled = isDraft
        ? await compileDraft.mutateAsync(variables)
        : await compilePublished.mutateAsync({ reference: target.reference, variables });
    } catch (error) {
      toast.error(error instanceof Error ? error.message : t('PLAYGROUND.COMPILE_FAILED'));
      return;
    }
    const entry: PlaygroundRun = {
      id,
      at: new Date().toISOString(),
      model: {
        ...('aliasId' in model.ref ? { aliasId: model.ref.aliasId } : model.ref),
        label: model.label,
      },
      variables,
      compiled,
      status: 'running',
    };
    setRuns((prev) => [entry, ...prev].slice(0, 20));
    setConfirmed(false);
    try {
      const outcome = await run.mutateAsync({
        prompt: promptRef,
        model: model.ref,
        produces: content.produces,
        segmentation: content.promptType === 'segmentation',
        async: runAsync,
        variables,
      });
      setRuns((prev) =>
        prev.map((r) =>
          r.id === id
            ? outcome.jobId
              ? {
                  ...r,
                  status: 'queued',
                  jobId: outcome.jobId,
                  ...(outcome.result?.status &&
                  outcome.result.status !== 'queued' &&
                  outcome.result.status !== 'processing'
                    ? { status: 'succeeded', result: outcome.result }
                    : {}),
                }
              : {
                  ...r,
                  status: 'succeeded',
                  result: outcome.result,
                  usage: (outcome.result?.usage as Record<string, number>) ?? undefined,
                  cost: (outcome.result?.cost as PlaygroundRun['cost']) ?? undefined,
                  latencyMs: (outcome.result?.diagnostics as { latencyMs?: number } | undefined)
                    ?.latencyMs,
                }
            : r
        )
      );
    } catch (error) {
      const message = error instanceof Error ? error.message : String(error);
      setRuns((prev) =>
        prev.map((r) => (r.id === id ? { ...r, status: 'failed', error: message } : r))
      );
    }
  };

  const canRun =
    Boolean(model) &&
    fit.data?.verdict !== 'cannot_run' &&
    (!needsConfirmation || confirmed) &&
    !run.isPending;
  const compare = runs.find((r) => r.id === compareId) ?? null;

  return (
    <div className="flex flex-col gap-4" data-testid="prompt-playground">
      {dirty && (
        <p className="rounded-lg bg-status-warning-bg px-3 py-2 text-sm text-status-warning-text">
          {t('PLAYGROUND.UNSAVED')}
        </p>
      )}

      <section>
        <h3 className="mb-2 text-sm font-semibold text-text">{t('PLAYGROUND.VARIABLES')}</h3>
        <VariableInputs
          variables={content.variables}
          values={variables}
          onChange={setVariables}
          providerId={fit.data?.model.providerId ?? model?.providerId}
        />
      </section>

      <section className="flex flex-col gap-2">
        <Select
          label={t('PLAYGROUND.MODEL')}
          items={models}
          selectedKey={modelId}
          onSelectionChange={(key) => setModelId(key ? String(key) : null)}
          data-testid="playground-model"
        >
          {(item) => (
            <SelectItem id={item.id} textValue={item.label}>
              <ModelOption choice={item} verdict={verdictById.get(item.id)} />
            </SelectItem>
          )}
        </Select>
        {!modelsPending && models.length === 0 && (
          <p
            className="text-sm text-status-warning-text"
            role="status"
            data-testid="playground-no-models"
          >
            {modelsFailed ? t('PLAYGROUND.MODELS_DENIED') : t('PLAYGROUND.NO_MODELS')}
          </p>
        )}
        {fit.data && (
          <div className="flex flex-col gap-1 text-sm" data-testid="playground-fit">
            <Chip size="sm" className={VERDICT_CLASSES[fit.data.verdict]}>
              {t(`FIT.${fit.data.verdict.toUpperCase()}`)}
            </Chip>
            {fit.data.reason && <p className="text-status-error-text">{fit.data.reason}</p>}
            {fit.data.adaptations
              .filter((a) => a.shown)
              .map((a, i) => (
                <p key={i} className="text-text-secondary">
                  · {a.message}
                </p>
              ))}
            {fit.data.droppedSettings.length > 0 && (
              <p className="text-text-secondary">
                {t('FIT.DROPPED_SETTINGS', { settings: fit.data.droppedSettings.join(', ') })}
              </p>
            )}
          </div>
        )}
        {estimate.data && (
          <p className="text-sm text-text-secondary" data-testid="playground-estimate">
            {t('PLAYGROUND.ESTIMATE', {
              cost:
                estimate.data.cost.totalCost == null
                  ? t('PLAYGROUND.COST_UNKNOWN')
                  : `$${estimate.data.cost.totalCost.toFixed(4)}`,
              passes: estimate.data.passCount,
            })}
          </p>
        )}
        {needsConfirmation && (
          <Checkbox
            isSelected={confirmed}
            onChange={setConfirmed}
            data-testid="playground-confirm-cost"
          >
            {t('PLAYGROUND.CONFIRM_COST', { threshold: `$${threshold.toFixed(2)}` })}
          </Checkbox>
        )}
        <div className="flex flex-wrap items-center gap-3">
          <Button
            variant="primary"
            onPress={handleRun}
            isDisabled={!canRun}
            data-testid="playground-run"
          >
            {run.isPending ? <Spinner size="sm" /> : null}
            {t('PLAYGROUND.RUN')}
          </Button>
          <Switch isSelected={runAsync} onChange={setRunAsync}>
            {t('PLAYGROUND.RUN_ASYNC')}
          </Switch>
          <Switch isSelected={showIr} onChange={setShowIr}>
            {t('PLAYGROUND.SHOW_IR')}
          </Switch>
        </div>
      </section>

      {latest && (
        <section className={compare ? 'grid grid-cols-1 gap-3 lg:grid-cols-2' : ''}>
          <ResultPane
            run={latest}
            showIr={showIr}
            onSave={
              latest.jobId && content.produces !== 'text' && content.produces !== 'json'
                ? () =>
                    save.mutate(latest.jobId!, {
                      onSuccess: () => toast.success(t('PLAYGROUND.SAVED')),
                      onError: () => toast.error(t('PLAYGROUND.SAVE_FAILED')),
                    })
                : undefined
            }
            saving={save.isPending}
          />
          {compare && <ResultPane run={compare} showIr={showIr} />}
        </section>
      )}

      {runs.length > 1 && (
        <section>
          <h3 className="mb-2 text-sm font-semibold text-text">{t('PLAYGROUND.RECENT')}</h3>
          <ul className="flex flex-col gap-1 text-sm">
            {runs.slice(1).map((r) => (
              <li
                key={r.id}
                className="flex items-center justify-between rounded px-2 py-1 hover:bg-surface-elevated-bg"
              >
                <span>
                  {new Date(r.at).toLocaleTimeString()} · {r.model.label} ·{' '}
                  {t(`RUN_STATUS.${r.status.toUpperCase()}`)}
                </span>
                <Button
                  size="sm"
                  variant={compareId === r.id ? 'primary' : 'ghost'}
                  onPress={() => setCompareId(compareId === r.id ? null : r.id)}
                >
                  {t('PLAYGROUND.COMPARE')}
                </Button>
              </li>
            ))}
          </ul>
        </section>
      )}
    </div>
  );
}

/** One picker row: the model's name and its fit verdict against the current prompt. */
function ModelOption({
  choice,
  verdict,
}: {
  choice: ModelChoice;
  verdict?: FitResponse['verdict'];
}) {
  const { t } = useI18n(['prompts']);
  return (
    <span className="flex items-center justify-between gap-2">
      <span>{choice.label}</span>
      {verdict && (
        <span className={`rounded px-1 text-xs ${VERDICT_CLASSES[verdict]}`}>
          {t(`FIT.${verdict.toUpperCase()}`)}
        </span>
      )}
    </span>
  );
}
