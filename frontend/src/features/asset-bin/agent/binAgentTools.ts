/**
 * The Asset Bin's side of the assistant's frontend tools, available on every page.
 *
 * `bin_add_assets` puts assets in the user's bin (local and undoable, so no card).
 * `bin_run_pipeline` starts one run per asset of a deployed manual- or agent-triggered
 * pipeline, the same `POST /pipelines/run-groups` the bin's Launch button sends, after the
 * user approves on a card. The bin then opens on the run's Activity, as a manual launch
 * does, so the user watches it where they always do.
 */
import { api } from '@/shared/api';
import { logger } from '@/utils/logger';
import { confirmToolAction } from '@/features/chat/runtime/toolConfirm';
import { useAssetBinStore } from '../store/assetBinStore';
import { toBinAssetType, toLaunchSubject } from '../utils/toBinItem';
import type { BinItem, BinItemInput, CreateRunGroupResponse, RunnablePipeline } from '../types';

interface AssetDetail {
  assetId: string;
  title?: string;
  name?: string;
  assetType?: string;
  thumbnailUrl?: string;
}

const strings = (v: unknown): string[] =>
  Array.isArray(v) ? v.filter((x): x is string => typeof x === 'string' && x.length > 0) : [];

async function binItemFor(assetId: string): Promise<BinItemInput | null> {
  try {
    const res = (await api.get<{ data?: AssetDetail }>(
      `assets/${encodeURIComponent(assetId)}`
    )) as { data?: AssetDetail };
    const asset = res.data;
    if (!asset) return null;
    return {
      ref: { kind: 'asset', assetId },
      display: {
        name: asset.title || asset.name || assetId,
        type: toBinAssetType(asset.assetType),
        ...(asset.thumbnailUrl ? { thumbnail: asset.thumbnailUrl } : {}),
      },
    };
  } catch (error) {
    logger.warn('[AssetBin] Assistant could not read an asset', { assetId, error: String(error) });
    return null;
  }
}

const summarize = (items: readonly BinItem[]) =>
  items.map((i) => ({
    refKey: i.refKey,
    ...(i.ref.kind === 'asset' ? { assetId: i.ref.assetId } : {}),
    name: i.display.name,
    type: i.display.type,
  }));

export async function addAssetsTool(args: Record<string, unknown>) {
  const ids = [...new Set(strings(args.assetIds))].slice(0, 100);
  if (ids.length === 0) return { ok: false, error: 'assetIds must name at least one asset' };
  const { actions } = useAssetBinStore.getState();
  if (args.clearFirst === true) actions.clearBin();
  const found = await Promise.all(ids.map(binItemFor));
  const inputs = found.filter((x): x is BinItemInput => x !== null);
  const before = useAssetBinStore.getState().items.length;
  // Not opened: the bin slides over the chat panel and would hide the run's approval
  // card; its badge shows the new count, and a run opens it on the Activity.
  actions.addItems(inputs);
  const items = useAssetBinStore.getState().items;
  return {
    ok: inputs.length > 0,
    added: items.length - before,
    notFound: ids.filter((_, i) => found[i] === null),
    bin: summarize(items),
  };
}

export async function runPipelineTool(
  args: Record<string, unknown>,
  toolCallId: string,
  t: (key: string, vars?: Record<string, unknown>) => string,
  onStarted: () => void
) {
  const pipelineId = typeof args.pipelineId === 'string' ? args.pipelineId : '';
  if (!pipelineId) return { ok: false, error: 'pipelineId is required' };
  const state = useAssetBinStore.getState();
  const wanted = new Set(strings(args.assetIds));
  const items =
    wanted.size > 0
      ? state.items.filter((i) => i.ref.kind === 'asset' && wanted.has(i.ref.assetId))
      : state.items;
  if (items.length === 0) {
    return { ok: false, error: 'No matching assets in the bin; add them with bin_add_assets.' };
  }

  // The same eligibility the bin's picker uses: deployed, runnable by this user, and
  // which of these assets its trigger accepts.
  let pipeline: RunnablePipeline | undefined;
  let environmentId: string;
  try {
    const res = (await api.post<{
      data?: { pipelines?: RunnablePipeline[]; environments?: string[] };
    }>('pipelines/runnable', { subjects: items.map(toLaunchSubject) })) as {
      data?: { pipelines?: RunnablePipeline[]; environments?: string[] };
    };
    pipeline = (res.data?.pipelines ?? []).find((p) => p.pipelineId === pipelineId);
    environmentId = pipeline?.environmentId || res.data?.environments?.[0] || '';
  } catch (error) {
    return { ok: false, error: `Could not check the pipeline: ${String(error)}` };
  }
  if (!pipeline) {
    return {
      ok: false,
      error:
        'That pipeline cannot run on these assets: it is not deployed, has no manual or agent trigger, or its trigger does not accept their type.',
    };
  }
  const compatible = new Set(pipeline.compatibleSubjectKeys);
  const runOn = items.filter((i) => compatible.has(i.refKey));
  if (runOn.length === 0) {
    return {
      ok: false,
      error: `The pipeline accepts ${pipeline.accepts.join(', ')}; none of these assets are.`,
    };
  }

  const approved = await confirmToolAction({
    toolCallId,
    kind: 'run',
    title: t('BIN.AGENT_RUN_TITLE', { name: pipeline.name }),
    details: [
      t('BIN.AGENT_RUN_COUNT', { count: runOn.length }),
      ...runOn.slice(0, 5).map((i) => i.display.name),
      ...(runOn.length > 5 ? [t('BIN.AGENT_RUN_MORE', { count: runOn.length - 5 })] : []),
      ...(runOn.length < items.length
        ? [t('BIN.AGENT_RUN_SKIPPED', { count: items.length - runOn.length })]
        : []),
    ],
    approveLabel: t('BIN.AGENT_RUN_APPROVE'),
  });
  if (!approved) return { ok: false, declined: true, error: 'The user declined the run.' };

  try {
    const res = (await api.post<{ data: CreateRunGroupResponse }>('pipelines/run-groups', {
      pipelineId,
      environmentId,
      subjects: runOn.map(toLaunchSubject),
      triggerFormValues:
        args.triggerFormValues && typeof args.triggerFormValues === 'object'
          ? args.triggerFormValues
          : {},
    })) as { data: CreateRunGroupResponse };
    const group = res.data;
    state.actions.setActiveRunGroup({
      runGroupId: group.runGroupId,
      pipelineId: group.pipelineId,
      pipelineName: group.pipelineName,
      totalSubjects: group.totalSubjects,
    });
    state.actions.openBin();
    state.actions.showActivity(group.runGroupId);
    onStarted();
    return {
      ok: true,
      runGroupId: group.runGroupId,
      pipelineName: group.pipelineName,
      runsStarted: group.totalSubjects,
      assets: summarize(runOn),
    };
  } catch (error) {
    const message =
      error && typeof error === 'object' && 'message' in error
        ? String((error as { message: unknown }).message)
        : String(error);
    return { ok: false, error: `The run did not start: ${message}` };
  }
}
