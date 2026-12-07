/**
 * Data for the Reframe editor: a plan's versions, save, review, render.
 *
 * A crop plan is a segment lane: `reframe.crop.<ratio>` for a ratio's default plan,
 * `reframe.crop.<ratio>.<name>` for a named one (several plans may share a ratio). So this
 * uses the segment plane exactly as every other lane editor does:
 *
 * - **Current** is the lane's `production` alias; a **draft** is a `candidate` newer than it
 *   (an Inference draft, or a version saved while the plan is held for review).
 * - **Save** writes the whole plan as a new version and makes it current (`destination:
 *   auto`). A plan held for review is the exception: the version lands as a draft and
 *   becomes current only when the review is approved, which the Asset Service enforces.
 *   The lane is created on first save (`POST schemas/reframe-crop-lanes`).
 * - **Send for review** pins a saved version and holds the lane for that review.
 * - **Render** launches Social-Reframe with the plan as the editor has it: a saved version
 *   by number, or the spans themselves when there are unsaved edits. Nothing has to be
 *   saved or reviewed first.
 */
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';

import { api, type ApiResponse } from '@/shared/api';

import {
  invalidateSegmentPlane,
  segmentsFromPages,
  useMarkerBars,
  useNamespaceSegments,
  usePromoteSegmentVersion,
  type SegmentItem,
} from '../api/segments';
import { asStaleBase } from '../api/segment-write';
import {
  CROP_LANE_PREFIX,
  fromSegmentItems,
  planFromLane,
  planNamespace,
  sourceSizeOf,
  toRenderSpans,
  toSegmentItems,
  type CropSpan,
  type PlanRef,
  type RatioSpec,
  type SourceSize,
} from './cropPlanModel';

export interface CropPlanVersion {
  version: number | null;
  spans: CropSpan[];
  /** The source size the plan was drawn on, when it says. */
  source: SourceSize | null;
  rows: SegmentItem[];
}

function toVersion(version: number | null | undefined, rows: SegmentItem[]): CropPlanVersion {
  return {
    version: version ?? null,
    spans: fromSegmentItems(rows),
    source: sourceSizeOf(rows),
    rows,
  };
}

/** A plan's draft (`candidate`) and current (`production`) versions. */
export function useCropPlanLane(assetId: string, plan: PlanRef | null) {
  const namespace = plan ? planNamespace(plan) : '';
  const enabled = !!plan;
  const draft = useNamespaceSegments(assetId, namespace, 'candidate', {
    enabled,
    autoFetchAll: true,
  });
  const approved = useNamespaceSegments(assetId, namespace, 'production', {
    enabled,
    autoFetchAll: true,
  });
  const draftVersion = draft.data?.pages[0]?.version ?? null;
  const approvedVersion = approved.data?.pages[0]?.version ?? null;
  const reviewHold =
    draft.data?.pages[0]?.reviewHold ?? approved.data?.pages[0]?.reviewHold ?? null;
  return {
    namespace,
    // A lane that does not exist yet (a custom ratio nobody saved) reads as empty, not
    // as an error: the editor starts a new plan.
    isLoading: enabled && (draft.isLoading || approved.isLoading),
    isFetchingMore: draft.isFetchingNextPage || approved.isFetchingNextPage,
    draft: toVersion(draftVersion, segmentsFromPages(draft.data)),
    approved: toVersion(approvedVersion, segmentsFromPages(approved.data)),
    reviewHold,
  };
}

interface EnsureLaneResponse {
  namespace: string;
  aspectRatio: string;
  created: boolean;
}

interface WriteResponse {
  namespace: string;
  version: number;
  alias: string;
  segmentCount: number;
}

export interface SaveCropPlanInput {
  plan: PlanRef;
  spans: CropSpan[];
  source: SourceSize;
  /** The version the edits were made on, for the stale-base guard. */
  base: { alias: 'candidate' | 'production'; version: number } | null;
  /** `auto` makes it current (the default); `candidate` keeps it a draft (to review it). */
  destination?: 'auto' | 'candidate';
}

/** Save the plan as a new version: current, or a draft when held for review. */
export function useSaveCropPlan(assetId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async ({ plan, spans, source, base, destination = 'auto' }: SaveCropPlanInput) => {
      const lane = await api.post<ApiResponse<EnsureLaneResponse>>('schemas/reframe-crop-lanes', {
        aspectRatio: plan.ratio.key,
        ...(plan.name.trim() ? { planName: plan.name.trim() } : {}),
      });
      const namespace = lane.data?.namespace ?? planNamespace(plan);
      try {
        const response = await api.post<ApiResponse<WriteResponse>>(
          `assets/${encodeURIComponent(assetId)}/segments`,
          {
            namespace,
            items: toSegmentItems(spans, source),
            destination,
            ...(base ? { base } : {}),
            producedBy: { label: 'Reframe editor' },
          }
        );
        return response.data;
      } catch (error) {
        throw asStaleBase(error, base?.version ?? null) ?? error;
      }
    },
    onSuccess: () => {
      void invalidateSegmentPlane(queryClient, assetId);
    },
  });
}

/** Make an unedited draft (an Inference draft) the current version, without rewriting it. */
export function usePromoteCropPlanDraft(assetId: string) {
  return usePromoteSegmentVersion(assetId);
}

export interface AssetCropPlan {
  namespace: string;
  plan: PlanRef;
  /** The marker bars showing it (one per alias), to match a selection against. */
  barIds: string[];
}

/** The crop plans this asset has, from its marker bars (one entry per lane). */
export function useCropPlans(assetId: string): AssetCropPlan[] {
  const { data: bars } = useMarkerBars(assetId);
  const byNamespace = new Map<string, AssetCropPlan>();
  for (const bar of bars ?? []) {
    if (!bar.namespace.startsWith(CROP_LANE_PREFIX)) continue;
    const known = byNamespace.get(bar.namespace);
    if (known) {
      known.barIds.push(bar.id);
      continue;
    }
    const plan = planFromLane(bar.namespace, bar.label);
    if (plan) byNamespace.set(bar.namespace, { namespace: bar.namespace, plan, barIds: [bar.id] });
  }
  return [...byNamespace.values()];
}

/** Hold the lane for a review that pins one of its versions. */
export function useHoldCropPlanForReview(assetId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async ({ namespace, reviewId }: { namespace: string; reviewId: string }) => {
      const response = await api.post<ApiResponse<{ version: number }>>(
        `assets/${encodeURIComponent(assetId)}/segments/review-hold`,
        { namespace, reviewId }
      );
      return response.data;
    },
    onSuccess: () => {
      void invalidateSegmentPlane(queryClient, assetId);
    },
  });
}

interface RunnablePipeline {
  pipelineId: string;
  name: string;
  environmentId: string;
  triggerForm: { name: string }[];
}

interface CreateRunGroupResponse {
  runGroupId: string;
  pipelineName: string;
}

export type RenderCropPlanInput =
  | { plan: PlanRef; version: number }
  | { plan: PlanRef; spans: CropSpan[]; source: SourceSize };

/**
 * Render a plan: launch Social-Reframe on this asset with a saved version pinned, or with
 * the editor's spans when they are not saved.
 * The pipeline is found by what it can do (a trigger form with `crop_plan`), not by id, so
 * a renamed or re-imported Social-Reframe still works.
 */
export function useRenderCropPlan(assetId: string) {
  return useMutation({
    mutationFn: async (input: RenderCropPlanInput) => {
      const subject = { kind: 'asset', assetId, assetType: 'video' };
      const runnable = await api.post<ApiResponse<{ pipelines: RunnablePipeline[] }>>(
        'pipelines/runnable',
        { subjects: [subject] }
      );
      const pipeline = (runnable.data?.pipelines ?? []).find((p) =>
        p.triggerForm?.some((field) => field.name === 'crop_plan')
      );
      if (!pipeline) {
        throw new Error(
          'No pipeline that renders crop plans is installed. Update Social Reframe to 1.3.0 or later.'
        );
      }
      const launched = await api.post<ApiResponse<CreateRunGroupResponse>>('pipelines/run-groups', {
        pipelineId: pipeline.pipelineId,
        environmentId: pipeline.environmentId,
        subjects: [subject],
        triggerFormValues: {
          crop_plan: {
            aspect_ratio: input.plan.ratio.key,
            ...(input.plan.name.trim() ? { plan_name: input.plan.name.trim() } : {}),
            ...('version' in input
              ? { version: input.version }
              : { spans: toRenderSpans(input.spans, input.source) }),
          },
        },
      });
      return launched.data;
    },
  });
}

/**
 * Draft with Inference: launch Smart-Crop-Analyze on this asset for one ratio. The draft
 * lands as a new candidate version of the ratio's lane when the run finishes.
 */
export function useInferCropPlan(assetId: string) {
  return useMutation({
    mutationFn: async ({ ratio }: { ratio: RatioSpec }) => {
      const subject = { kind: 'asset', assetId, assetType: 'video' };
      const runnable = await api.post<ApiResponse<{ pipelines: RunnablePipeline[] }>>(
        'pipelines/runnable',
        { subjects: [subject] }
      );
      const pipeline = (runnable.data?.pipelines ?? []).find((p) =>
        /smart[\s_-]*crop[\s_-]*analy/i.test(p.name)
      );
      if (!pipeline) {
        throw new Error('The Smart-Crop-Analyze pipeline is not installed.');
      }
      const values = { aspect_ratios: [ratio.key] };
      const launched = await api.post<ApiResponse<CreateRunGroupResponse>>('pipelines/run-groups', {
        pipelineId: pipeline.pipelineId,
        environmentId: pipeline.environmentId,
        subjects: [subject],
        triggerFormValues: values,
      });
      return launched.data;
    },
  });
}

interface RenderRunGroup {
  counts: { pending: number; started: number; failedStart: number };
  executionCounts: {
    running: number;
    succeeded: number;
    failed: number;
    timedOut: number;
    aborted: number;
  };
  subjects: { executionId?: string; status: string }[];
}

interface TimelineStep {
  stepName: string;
  status: string;
  errorMessage?: string | null;
}

export type RenderOutcome =
  | { state: 'running' }
  | { state: 'succeeded' }
  | { state: 'failed'; message: string | null };

/** How long the editor follows a render before it stops asking. */
export const RENDER_WATCH_MS = 30 * 60 * 1000;

/** How often the editor asks for a running render's outcome. */
export const RENDER_OUTCOME_POLL_MS = 10_000;

/** The first failed step's message, without the AWS SDK framing around it. */
export function renderFailureMessage(steps: TimelineStep[]): string | null {
  const failed = steps.find((step) => step.status === 'failed' && step.errorMessage);
  if (!failed?.errorMessage) return null;
  const message = failed.errorMessage
    .replace(/An error occurred \([A-Za-z]+\) when calling the [A-Za-z]+ operation: /, '')
    .trim();
  return message.length > 300 ? `${message.slice(0, 297)}...` : message;
}

/**
 * Follow a render's run group until it settles, and say why it failed when it did.
 * Polls every 10 s while `render` is set. `onSettled` is called once, from the query
 * (not from render), with the outcome, or with `gave_up` after {@link RENDER_WATCH_MS}.
 */
export function useRenderOutcome(
  render: { runGroupId: string; at: number } | null,
  onSettled: (outcome: SettledRender) => void
) {
  // The query reads the latest options on every fetch, so `onSettled` is never stale.
  return useQuery({
    // Outside the asset's key tree, so refreshing the asset when it lands does not re-run this.
    queryKey: ['reframe-render', render?.runGroupId ?? null],
    enabled: Boolean(render),
    refetchInterval: (query) =>
      query.state.data?.state === 'running' ? RENDER_OUTCOME_POLL_MS : false,
    queryFn: async (): Promise<RenderOutcome | SettledRender> => {
      const outcome = await readRenderOutcome(render!.runGroupId);
      if (outcome.state === 'running') {
        if (Date.now() - render!.at <= RENDER_WATCH_MS) return outcome;
        onSettled({ state: 'gave_up' });
        return { state: 'gave_up' };
      }
      onSettled(outcome);
      return outcome;
    },
  });
}

export type SettledRender = Exclude<RenderOutcome, { state: 'running' }> | { state: 'gave_up' };

/** One look at a render's run group: still running, done, or failed (with the reason). */
export async function readRenderOutcome(runGroupId: string): Promise<RenderOutcome> {
  const response = await api.get<ApiResponse<RenderRunGroup>>(
    `pipelines/run-groups/${encodeURIComponent(runGroupId)}`
  );
  const group = response.data;
  if (!group) return { state: 'running' };
  const { counts, executionCounts: runs } = group;
  if (counts.pending > 0 || runs.running > 0) return { state: 'running' };
  const failed = counts.failedStart + runs.failed + runs.timedOut + runs.aborted;
  if (failed === 0) return runs.succeeded > 0 ? { state: 'succeeded' } : { state: 'running' };
  const executionId = group.subjects.find((s) => s.executionId)?.executionId;
  if (!executionId) return { state: 'failed', message: null };
  try {
    const timeline = await api.get<ApiResponse<{ timeline: TimelineStep[] }>>(
      `pipelines/executions/${encodeURIComponent(executionId)}/timeline`
    );
    return { state: 'failed', message: renderFailureMessage(timeline.data?.timeline ?? []) };
  } catch {
    return { state: 'failed', message: null };
  }
}
