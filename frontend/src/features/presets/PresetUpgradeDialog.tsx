/**
 * PresetUpgradeDialog — re-point every stale instance of a preset.
 *
 * The provenance chip already nudges "this instance is behind its preset, review?" for
 * the one node in front of you. That is the wrong granularity for whoever published the
 * preset: they have just released v2 of something thirty pipelines were built on, and
 * had no way to find the instances still on v1, let alone move them. This is that
 * operation, and the planning logic lives in `presetUpgradePlan.ts` where it can be
 * tested as pure functions.
 *
 * ## Plan, then apply — the plan IS the dry run
 *
 * A bulk write over pipeline definitions cannot be a single button. The dialog reads
 * every candidate pipeline first and shows exactly which instances would move and from
 * what, so "upgrade 7 instances across 3 pipelines" is a statement the reader can check
 * before it happens rather than a claim afterwards.
 *
 * ## What it deliberately does not do
 *
 * - **It does not deploy.** `PATCH /pipelines/{id}` bumps the pipeline version and
 *   snapshots it; the running state machine keeps serving the old definition until
 *   someone deploys. Said out loud in the dialog, because otherwise the natural reading
 *   of "upgraded" is "live", and a bulk write that silently redeployed thirty production
 *   pipelines would be a far more dangerous button than this one.
 * - **It does not roll back.** Each PATCH is its own request; there is no transaction to
 *   join. Partial completion is therefore a real outcome and is reported per pipeline
 *   rather than collapsed into one toast — a summary saying "5 of 7" with no indication
 *   of WHICH 5 leaves the reader with more work than they started with. Every write is
 *   individually recoverable through the pipeline's own version history.
 * - **It does not touch a reference it cannot verify.** An imported pipeline's
 *   `tenant`-origin provenance may name the template author's preset rather than the
 *   reader's — a preset id is unique only within a tenant — so those are counted and
 *   reported, never guessed at.
 */

import { useMemo, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { AlertTriangle, Check, X } from 'lucide-react';
import { Button, Dialog, Spinner, toast } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { localizePreset } from '@/features/workflow-canvas/utils/localizedManifestText';
import { logger } from '@/utils/logger';
import { api, ApiError } from '@/shared/api';
import type { ApiResponse } from '@/shared/api';
import { usePipelines, useUpdatePipeline, pipelineKeys } from '@/features/pipelines/api';
import type { Pipeline } from '@/features/pipelines/types';
import type { NodePreset } from '@/features/workflow-canvas/api/presetTypes';
import {
  buildUpgradedConfiguration,
  planPresetUpgrade,
  targetMarker,
  type UpgradePlanEntry,
} from './presetUpgradePlan';

export interface PresetUpgradeDialogProps {
  isOpen: boolean;
  onClose: () => void;
  preset: NodePreset;
}

/** Per-pipeline outcome of the apply pass. */
type ApplyResult = { pipelineId: string; ok: boolean; message?: string };

/**
 * How many candidate pipelines to read.
 *
 * The used-by filter is served by the search projection and is cheap; the DETAIL reads
 * are one request each, so the count is the cost. A cap keeps a widely-used preset from
 * firing hundreds of requests at page open — and the dialog says when it has hit the
 * cap, because a silently truncated plan is a plan that lies about its own completeness.
 */
const CANDIDATE_LIMIT = 50;

export function PresetUpgradeDialog({ isOpen, onClose, preset }: PresetUpgradeDialogProps) {
  const { t, currentLanguage } = useI18n(['workflows', 'common']);
  // Shown text in the reader's language; edits and requests use `preset` itself.
  const shown = localizePreset(preset, currentLanguage);
  const updatePipeline = useUpdatePipeline();
  const [results, setResults] = useState<ApplyResult[] | null>(null);
  const [isApplying, setIsApplying] = useState(false);

  // Candidates come from the same `usesPreset` projection the "used by" link uses, so
  // the two can never disagree about which pipelines reference this preset.
  const usesPreset = `${preset.presetId}@${preset.origin}`;
  const candidates = usePipelines({ usesPreset, pageSize: CANDIDATE_LIMIT });

  const candidateIds = useMemo(
    () => (candidates.data ?? []).map((pipeline) => pipeline.pipelineId),
    [candidates.data]
  );

  /**
   * Full definitions for the candidates.
   *
   * One query over the whole set rather than a detail hook per pipeline: the number of
   * candidates is data-dependent, and a hook per row would change the hook count between
   * renders. The pipelines LIST payload omits `configuration`, so these reads are not
   * optional — the plan cannot be computed without them.
   */
  const details = useQuery({
    queryKey: [...pipelineKeys.all, 'preset-upgrade-details', usesPreset, candidateIds],
    queryFn: async () => {
      const loaded = await Promise.all(
        candidateIds.map((id) => api.get<ApiResponse<Pipeline>>(`pipelines/${id}`))
      );
      return loaded.map((response) => response.data);
    },
    enabled: isOpen && candidateIds.length > 0,
    staleTime: 0,
  });

  const plan = useMemo(() => planPresetUpgrade(details.data ?? [], preset), [details.data, preset]);

  const byId = useMemo(() => {
    const map = new Map<string, Pipeline>();
    for (const pipeline of details.data ?? []) map.set(pipeline.pipelineId, pipeline);
    return map;
  }, [details.data]);

  const isLoading = candidates.isLoading || details.isLoading;
  const isError = candidates.isError || details.isError;
  const atCap = candidateIds.length >= CANDIDATE_LIMIT;

  const apply = async () => {
    setIsApplying(true);
    const collected: ApplyResult[] = [];
    // Sequential, not `Promise.all`. Each PATCH revalidates the whole graph against the
    // live node catalog, and a failure part-way through is information the reader needs
    // in order — a parallel burst makes "which ones landed" harder to answer, for no
    // benefit on a handful of pipelines.
    for (const entry of plan.entries) {
      const pipeline = byId.get(entry.pipelineId);
      if (!pipeline) {
        collected.push({
          pipelineId: entry.pipelineId,
          ok: false,
          message: t('PRESETS.UPGRADE.ERROR_NOT_LOADED'),
        });
        continue;
      }
      try {
        await updatePipeline.mutateAsync({
          id: entry.pipelineId,
          data: { configuration: buildUpgradedConfiguration(pipeline, preset) },
        });
        collected.push({ pipelineId: entry.pipelineId, ok: true });
      } catch (err) {
        logger.warn('[PresetUpgradeDialog] Pipeline upgrade failed', {
          pipelineId: entry.pipelineId,
          presetId: preset.presetId,
          err,
        });
        collected.push({
          pipelineId: entry.pipelineId,
          ok: false,
          message: ApiError.isApiError(err) ? err.message : t('PRESETS.MANAGEMENT.ERROR_GENERIC'),
        });
      }
    }
    setResults(collected);
    setIsApplying(false);

    const failed = collected.filter((result) => !result.ok).length;
    if (failed === 0) {
      toast.success(t('PRESETS.UPGRADE.SUCCESS', { count: collected.length }));
    } else {
      // Not a success toast with a footnote: a partial bulk write is its own outcome,
      // and the per-row detail below is the actionable part.
      toast.error(t('PRESETS.UPGRADE.PARTIAL', { failed, total: collected.length }));
    }
  };

  return (
    <Dialog isOpen={isOpen} onClose={onClose} size="lg" aria-label={t('PRESETS.UPGRADE.TITLE')}>
      <div className="flex max-h-[80vh] flex-col gap-4 overflow-y-auto">
        <div className="border-b border-border pb-3">
          <h2 className="text-lg font-semibold text-text">{t('PRESETS.UPGRADE.TITLE')}</h2>
          <p className="mt-1 text-sm text-text-secondary">
            {t('PRESETS.UPGRADE.DESCRIPTION', {
              name: shown.name,
              target: targetMarker(preset),
            })}
          </p>
        </div>

        {isLoading ? (
          <div className="flex justify-center py-10" data-testid="preset-upgrade-loading">
            <Spinner size="lg" label={t('PRESETS.UPGRADE.LOADING')} />
          </div>
        ) : isError ? (
          <p className="text-sm text-danger" role="alert">
            {t('PRESETS.UPGRADE.LOAD_ERROR')}
          </p>
        ) : (
          <>
            {plan.entries.length === 0 ? (
              <p className="py-6 text-sm text-text-secondary" data-testid="preset-upgrade-empty">
                {/* Says which of the two "nothing to do" cases this is. "No pipelines
                    use this preset" and "all 12 instances are already current" look
                    identical as an empty list and mean very different things. */}
                {plan.currentCount > 0
                  ? t('PRESETS.UPGRADE.ALL_CURRENT', { count: plan.currentCount })
                  : t('PRESETS.UPGRADE.NO_USAGE')}
              </p>
            ) : (
              <>
                <p className="text-sm text-text">
                  {t('PRESETS.UPGRADE.SUMMARY', {
                    instances: plan.instanceCount,
                    pipelines: plan.entries.length,
                  })}
                </p>
                <ul className="divide-y divide-border" data-testid="preset-upgrade-plan">
                  {plan.entries.map((entry) => (
                    <PlanRow
                      key={entry.pipelineId}
                      entry={entry}
                      target={targetMarker(preset)}
                      result={results?.find((r) => r.pipelineId === entry.pipelineId)}
                    />
                  ))}
                </ul>
                {/* The single most important sentence in this dialog. */}
                <p className="text-xs text-warning" role="status">
                  {t('PRESETS.UPGRADE.NO_DEPLOY_WARNING')}
                </p>
              </>
            )}

            {plan.foreignCount > 0 && (
              <p
                className="flex items-start gap-2 text-xs text-text-secondary"
                data-testid="preset-upgrade-foreign"
              >
                <AlertTriangle size={14} className="mt-0.5 shrink-0" aria-hidden="true" />
                {t('PRESETS.UPGRADE.FOREIGN', { count: plan.foreignCount })}
              </p>
            )}
            {atCap && (
              <p className="text-xs text-text-secondary" data-testid="preset-upgrade-capped">
                {t('PRESETS.UPGRADE.CAPPED', { limit: CANDIDATE_LIMIT })}
              </p>
            )}
          </>
        )}

        <div className="flex justify-end gap-2 border-t border-border pt-3">
          <Button variant="ghost" onPress={onClose} isDisabled={isApplying}>
            {results ? t('common:ACTIONS.CLOSE') : t('common:ACTIONS.CANCEL')}
          </Button>
          {/* Hidden once applied rather than disabled: re-running against a stale plan
              would re-PATCH pipelines that already moved, bumping their version again
              for no change. */}
          {!results && plan.entries.length > 0 && (
            <Button
              variant="primary"
              onPress={() => void apply()}
              isDisabled={isApplying || isLoading}
            >
              {isApplying ? (
                <Spinner size="sm" label={t('PRESETS.UPGRADE.APPLYING')} />
              ) : (
                t('PRESETS.UPGRADE.SUBMIT', { count: plan.instanceCount })
              )}
            </Button>
          )}
        </div>
      </div>
    </Dialog>
  );
}

function PlanRow({
  entry,
  target,
  result,
}: {
  entry: UpgradePlanEntry;
  target: string;
  result?: ApplyResult;
}) {
  return (
    <li className="py-2">
      <div className="flex items-center gap-2">
        <span className="font-medium text-text">{entry.pipelineName}</span>
        {result?.ok === true && <Check size={14} className="text-success" aria-label="upgraded" />}
        {result?.ok === false && <X size={14} className="text-danger" aria-label="failed" />}
      </div>
      <ul className="mt-0.5 space-y-0.5">
        {entry.instances.map((instance) => (
          <li key={instance.instanceId} className="text-xs text-text-secondary">
            <span className="font-mono">{instance.alias}</span> · {instance.recorded} → {target}
          </li>
        ))}
      </ul>
      {result?.message && (
        <p className="mt-1 text-xs text-danger" role="alert">
          {result.message}
        </p>
      )}
    </li>
  );
}

export default PresetUpgradeDialog;
