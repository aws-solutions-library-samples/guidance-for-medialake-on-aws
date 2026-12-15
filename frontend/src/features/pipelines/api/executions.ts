/**
 * Execution API Hooks
 *
 * CRUD hooks via createResourceHooks factory for pipeline executions.
 * Includes retry action mutation.
 */

import { useMemo } from 'react';
import { useMutation, useQueries, useQuery, useQueryClient } from '@tanstack/react-query';
import {
  api,
  createQueryKeys,
  createResourceHooks,
  createFlexibleActionMutation,
} from '@/shared/api';
import type { ApiResponse } from '@/shared/api';
import type { DocumentRole, Execution, MediaKind, TimelineEntry } from '../types';
import { takenHandleFromOutput } from '../components/runStepModel';

// Filter Types

/**
 * Query params for the executions list endpoint. Names match the backend
 * (`GET /pipelines/executions`): free-text `q`, `status` (comma-separated,
 * multi-value), `pipeline_id` (likewise), and a
 * `sort_by`/`sort_order` pair. Valid `sort_by` values are
 * `start_time | end_time | duration_seconds | status | pipeline_name` (others are
 * ignored server-side and fall back to `start_time desc`).
 */
export interface ExecutionFilters {
  q?: string;
  /**
   * One or more statuses, comma-separated (`failed,timed_out`). The API ORs the
   * listed values, so a multi-select filter can pass all of its selections.
   */
  status?: string;
  /**
   * One or more pipelines, comma-separated (`pipe-1,pipe-2`). The API ORs the listed
   * values, so the Hub's pipeline multi-select can pass all of its selections.
   *
   * It was single-value until the Hub gained that filter, on the argument that its
   * only callers were the "executions of THIS pipeline" lenses. Those callers pass one
   * id and are unaffected — a one-element `terms` means the same thing as the old
   * `term`. Note the old behaviour for two ids was a 422, not an empty page, so
   * nothing was silently relying on the narrower shape.
   */
  pipeline_id?: string;
  /**
   * Pipelines as a reader knows them, comma-separated: LINEAGE ids, which is what
   * the pipeline filter lists and sends. A default pipeline that was installed again
   * has a new `pipeline_id` and the same lineage, so its runs stay one group.
   * `pipeline_id` above is one exact incarnation: what a pipeline's own canvas lists.
   */
  pipeline?: string;
  /**
   * Facets — what started the run + which environment/alias it ran under.
   *
   * Both are comma-separated and multi-value, the same shape and contract as
   * `status`: `trigger_source=a,b` ORs the values, and an empty value widens back to
   * "all" rather than matching nothing. The controls in front of them are still
   * free-text inputs, so today this means a typed `a,b` filters as expected instead
   * of being sent verbatim and matching no run.
   */
  trigger_source?: string;
  environment?: string;
  /** Hot-Window date range (ISO). */
  startTimeAfter?: string;
  startTimeBefore?: string;
  /**
   * Correlation view. Single-valued, like `runGroupId`: a correlation is one story
   * by construction. `correlationId` = every run in the story; `causeExecutionId` =
   * the runs one execution directly started; `rootExecutionId` = a root's whole tree.
   */
  correlationId?: string;
  causeExecutionId?: string;
  rootExecutionId?: string;
  /** The runs one Publish Event per Item step started. Single-valued, like `runGroupId`. */
  fanOutGroupId?: string;
  /** OQ-11 — is_test runs are excluded unless this is true. */
  include_test?: boolean;
  sort_by?: string;
  sort_order?: 'asc' | 'desc';
  /**
   * Where rows with no value for `sort_by` land. Only meaningful on the nullable
   * fields (`end_time`, `duration_seconds`), where the datastore default would
   * otherwise put still-running executions first on an ascending sort.
   */
  sort_nulls?: 'first' | 'last';
  /**
   * Stable secondary sort applied after `sort_by`, so ties in a low-cardinality
   * primary (status, a rounded duration) have a defined order instead of an
   * arbitrary one. The API appends its own UNIQUE final key on top of this for
   * cursor stability — this pair only controls the ordering a reader sees.
   */
  secondary_sort_by?: string;
  secondary_sort_order?: 'asc' | 'desc';
}

// Query Keys

export const executionKeys = createQueryKeys<ExecutionFilters>('executions');

// CRUD Hooks (via factory)

/**
 * How long a fetched execution list counts as fresh.
 *
 * Exported because the socket-down poll fallback must not fire faster than this:
 * `refetch()` on an infinite query refetches EVERY loaded page, so polling below the
 * staleness window just re-fetches rows the cache already considers current — at 100
 * rows a page and auto-paging, that is hundreds of rows per tick.
 */
export const EXECUTIONS_STALE_TIME_MS = 15 * 1000;

const hooks = createResourceHooks<
  Execution,
  Record<string, unknown>,
  Record<string, unknown>,
  ExecutionFilters
>({
  name: 'Execution',
  basePath: 'pipelines/executions',
  keys: executionKeys,
  keyField: 'executionId',
  staleTime: EXECUTIONS_STALE_TIME_MS,
});

export const useExecutions = hooks.useList;
export const useExecution = hooks.useDetail;
/** Cursor/infinite variant for the data-grid server mode ("load more"). */
export const useExecutionsInfinite = hooks.useInfiniteList;

// Filter facets — GET /pipelines/executions/facets

/**
 * The axes the facets endpoint enumerates. Byte-identical to the LIST endpoint's
 * query-param names, because the value read off an axis is used to build the very
 * filter that axis controls.
 */
export type ExecutionFacetAxis = 'status' | 'pipeline' | 'trigger_source' | 'environment';

/** One selectable option, with how many runs carry it. */
export interface ExecutionFacetValue {
  value: string;
  count: number;
  /**
   * Display text, present only where the value is not its own label — a pipeline's
   * value is its lineage id and its label is its name. Absent (never `null`) otherwise, so
   * "no separate label" is one test: show the value.
   */
  label?: string;
}

export interface ExecutionFacet {
  axis: ExecutionFacetAxis;
  values: ExecutionFacetValue[];
  /** The server's bucket cap was hit, so this list is incomplete — say so in the UI. */
  truncated: boolean;
}

/**
 * The filters that narrow the facets, declared as a SUBSET of the list's filters.
 *
 * Written as a `Pick` rather than a fresh interface so the relationship is enforced
 * rather than remembered: a facet filter cannot drift to a different name than the
 * list param it mirrors, and the only things excluded are the ones that do not change
 * WHICH runs match (sorting, paging).
 */
export type ExecutionFacetFilters = Pick<
  ExecutionFilters,
  | 'q'
  | 'status'
  | 'pipeline_id'
  | 'pipeline'
  | 'trigger_source'
  | 'environment'
  | 'startTimeAfter'
  | 'startTimeBefore'
  | 'include_test'
>;

/**
 * Query key namespace for the facet lists, deliberately OUTSIDE `executionKeys.lists()`.
 *
 * This placement is load-bearing. React Query matches `invalidateQueries` by key PREFIX,
 * and `useExecutionWebSocket` invalidates `executionKeys.lists()` on every inbound
 * message on the tenant-wide executions channel — as do the retry/resume/abort and
 * batch-retry mutations. Nested under `lists()`, this query was swept up by all of them:
 * on a tenant with runs in flight, every status transition triggered a fresh
 * four-aggregation OpenSearch request, and the option lists re-counted underneath an
 * open popover. Those are the two costs `FACETS_STALE_TIME_MS` and the no-polling
 * decision exist to avoid, so being in that net silently undid both.
 *
 * Freshness is governed instead by `staleTime` and by the key itself: every distinct
 * filter state is its own key, so the options refresh as the user narrows. Invalidate
 * this namespace explicitly if a caller ever needs to force a refresh.
 */
export const executionFacetKeys = {
  all: () => executionKeys.custom('facets'),
} as const;

/**
 * How long a facet response counts as fresh.
 *
 * Deliberately much longer than the list's 15s, and NOT polled. The options list is
 * rendered inside an open popover, so refetching on the list's cadence would reorder
 * and re-count the very rows a user is reaching for — a control that moves under the
 * pointer is worse than a count that is a minute old. Counts are an aid for choosing a
 * filter, not a live readout.
 */
const FACETS_STALE_TIME_MS = 60 * 1000;

/** Facet axes keyed by axis, so a caller reads `facets.pipeline` directly. */
export type ExecutionFacetsByAxis = Partial<Record<ExecutionFacetAxis, ExecutionFacet>>;

/** Module-level so React Query can memoize on it rather than re-running each render. */
function toFacetsByAxis(response: ApiResponse<{ facets: ExecutionFacet[] }>) {
  const byAxis: ExecutionFacetsByAxis = {};
  for (const facet of response.data?.facets ?? []) byAxis[facet.axis] = facet;
  return byAxis;
}

function toFacetSearchParams(filters: ExecutionFacetFilters): string {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(filters)) {
    // `false` for include_test is the server default, so omitting it keeps the query
    // key (and the cache entry) identical to the unfiltered case.
    if (value === undefined || value === '' || value === false) continue;
    search.set(key, String(value));
  }
  // Sorted so two objects describing the same filter state produce one cache entry
  // rather than one per key insertion order.
  search.sort();
  return search.toString();
}

/**
 * Fetch what is selectable on each execution filter axis (pipelines, statuses,
 * trigger sources, environments) with a count per value.
 *
 * Sends the SAME filters as the list, so the options describe the runs the caller
 * would actually get — with the one deliberate exception the server applies: each axis
 * is counted as if its own selection were not set, so a multi-select can still show
 * the siblings of a value already picked.
 *
 * EAGER BY DEFAULT, and that is a decision rather than an oversight. It would be
 * cheaper to wait until someone opens a filter popover, since nothing renders a count
 * before then — but the first open is exactly the moment the options need to already be
 * there. Deferring puts an empty or half-populated panel in front of the user at the
 * one instant they are looking at it, and "no values on this axis yet" is
 * indistinguishable from the truthful version of that message. One aggregation request
 * per page visit, in parallel with the first page of rows, buys a filter panel that is
 * populated the first time it is opened. `enabled` exists for callers that genuinely
 * have no filter UI mounted; do not pass `false` here to save a request.
 *
 * Errors are not surfaced as a page failure. A 503 (search unavailable) leaves the
 * axes empty and the controls say they have no values to offer, which is honest and
 * leaves the list itself — which has its own degraded banner — readable.
 */
export function useExecutionFacets(filters: ExecutionFacetFilters, enabled = true) {
  const queryString = toFacetSearchParams(filters);

  return useQuery({
    // Keyed on the serialized filters, not the object, so an identical filter state
    // built from a new object literal hits the cache instead of refetching. The `facets`
    // namespace sits outside `lists()` on purpose — see `executionFacetKeys`.
    queryKey: [...executionFacetKeys.all(), queryString],
    queryFn: async () => {
      const response = await api.get<ApiResponse<{ facets: ExecutionFacet[] }>>(
        `pipelines/executions/facets${queryString ? `?${queryString}` : ''}`
      );
      return response;
    },
    select: toFacetsByAxis,
    enabled,
    staleTime: FACETS_STALE_TIME_MS,
    // One retry at most: the filter panel should populate or not, quickly. Hammering a
    // degraded search service to fill in option counts helps nobody.
    retry: 1,
  });
}

// Per-asset executions — GET /pipelines/executions?assetId=…

interface ExecutionListResponse {
  items: Execution[];
}

/**
 * Fetch the executions that touched a given asset (the per-asset Pipelines
 * history lens). Backed by the list endpoint's `assetId` filter, which applies
 * the mandatory `involved_assets` predicate server-side. Lives under
 * `executionKeys.lists()`, so the execution channel (`useExecutionWebSocket`,
 * mounted by the consuming panel) refreshes it when a run on the asset moves;
 * there is no timer poll.
 *
 * `include=produced` hydrates each item's produced[] deep-link
 * refs for the Files cross-links; deployments predating 5.5 ignore the param.
 */
export function useAssetExecutions(assetId: string | undefined) {
  return useQuery({
    queryKey: [...executionKeys.lists(), 'byAsset', assetId ?? ''],
    queryFn: async () => {
      const response = await api.get<ApiResponse<ExecutionListResponse>>(
        `pipelines/executions?assetId=${encodeURIComponent(assetId!)}&pageSize=100&include=produced`
      );
      return (response.data?.items ?? []) as Execution[];
    },
    enabled: !!assetId,
    staleTime: 15 * 1000,
  });
}

// As-ran snapshot (Visual Replay) — GET /executions/{id}/snapshot

export interface ExecutionSnapshot {
  executionId: string;
  pipelineId: string;
  pipelineVersion: number | null;
  /** True when the graph is the as-ran snapshot; false = current-def fallback. */
  isAsRan: boolean;
  /** Serialized pipeline configuration (same shape the canvas deserializes). */
  configuration: Record<string, unknown>;
}

/**
 * Fetch the pipeline graph as it existed at the version a run executed, so the
 * canvas can replay the exact definition that ran. Falls back to the
 * current definition server-side (`isAsRan: false`) for runs predating snapshots.
 */
export function useExecutionSnapshot(executionId: string | undefined) {
  return useQuery({
    queryKey: [...executionKeys.detail(executionId ?? ''), 'snapshot'],
    queryFn: async () => {
      const response = await api.get<ApiResponse<ExecutionSnapshot>>(
        `pipelines/executions/${encodeURIComponent(executionId!)}/snapshot`
      );
      return response.data as ExecutionSnapshot;
    },
    enabled: !!executionId,
    staleTime: 60 * 1000, // as-ran graph is immutable
  });
}

// Step Timeline — GET /pipelines/executions/{id}/timeline

interface TimelineResponse {
  executionId: string;
  timeline: TimelineEntry[];
}

/**
 * Fetch an execution's step timeline (one entry per node, attempts aggregated).
 * Backed by the real timeline endpoint. Polls while the
 * execution may still be in-flight (caller passes `live`).
 */
export function useExecutionTimeline(executionId: string | undefined, live = false) {
  return useQuery({
    queryKey: [...executionKeys.detail(executionId ?? ''), 'timeline'],
    queryFn: async () => {
      const response = await api.get<ApiResponse<TimelineResponse>>(
        `pipelines/executions/${encodeURIComponent(executionId!)}/timeline`
      );
      return (response.data?.timeline ?? []) as TimelineEntry[];
    },
    enabled: !!executionId,
    staleTime: 5 * 1000,
    refetchInterval: live ? 3000 : false,
  });
}

// Step Logs — GET .../steps/{stepId}/logs

/** One CloudWatch log line, scoped to the step's node_run_id + time window. */
export interface StepLogLine {
  timestamp: number | null;
  message: string;
  logStream: string;
}

export interface StepLogsResponse {
  executionId: string;
  stepId: string;
  /** The redrive epoch actually served — never silently a different attempt. */
  attempt: number;
  logLines: StepLogLine[];
  truncated: boolean;
  /** Opaque CloudWatch cursor; present only when more lines remain. */
  nextToken: string | null;
  order: 'asc' | 'desc';
  logGroup: string | null;
  /** The exact stream, when the step recorded one (narrows the tail). */
  logStream: string | null;
  nodeRunId: string | null;
  /**
   * Configured retention in days; 0 means the log groups never expire. Paired
   * with `logsExpired` this is what lets the UI say "these aged out" instead of
   * rendering an expired step as one that was silent.
   */
  retentionDays: number;
  logsExpired: boolean;
  /** Epoch-ms bounds of the window that was queried (null when unknown). */
  windowStart: number | null;
  windowEnd: number | null;
}

export interface UseStepLogsOptions {
  /** Gate the fetch — the panel only queries CloudWatch once it is open. */
  enabled?: boolean;
  /** Specific redrive epoch. Omit for the latest attempt. */
  attempt?: number;
  /** Newest-first when 'desc'. Server-side, so it agrees with the cursor. */
  order?: 'asc' | 'desc';
  /** Substring filter, pushed DOWN to CloudWatch (not filtered client-side). */
  q?: string;
  /** Cursor from a previous page's `nextToken`. */
  nextToken?: string;
  limit?: number;
  /** Poll while the step is still running so a live tail advances. */
  live?: boolean;
}

/**
 * Fetch a step's logs via the on-demand scoped CloudWatch Logs query (no
 * console access). Works for any step status, not just failures: a
 * succeeded step's logs are just as often the thing an operator needs.
 *
 * Enabled only when the caller opens the panel. A 403 surfaces the distinct
 * permission-denied state (the caller lacks `pipelines:read_logs`), an empty
 * `logLines` array the distinct empty state, and `logsExpired` the distinct
 * aged-out state — three different truths that must not collapse into one.
 */
export function useStepLogs(
  pipelineId: string | undefined,
  executionId: string | undefined,
  stepId: string | undefined,
  options: UseStepLogsOptions = {}
) {
  const { enabled = false, attempt, order, q, nextToken, limit, live = false } = options;
  const search = new URLSearchParams();
  if (attempt !== undefined) search.set('attempt', String(attempt));
  if (order) search.set('order', order);
  if (q) search.set('q', q);
  if (nextToken) search.set('nextToken', nextToken);
  if (limit !== undefined) search.set('limit', String(limit));
  const queryString = search.toString();

  return useQuery({
    queryKey: [
      ...executionKeys.detail(executionId ?? ''),
      'stepLogs',
      pipelineId ?? '',
      stepId ?? '',
      // Every server-side parameter is part of the key: `q` and `order` change
      // WHICH lines come back, so a cached page from different params would be
      // the wrong answer rather than a stale one.
      queryString,
    ],
    queryFn: async () => {
      const response = await api.get<ApiResponse<StepLogsResponse>>(
        `pipelines/${encodeURIComponent(pipelineId!)}/executions/${encodeURIComponent(
          executionId!
        )}/steps/${encodeURIComponent(stepId!)}/logs${queryString ? `?${queryString}` : ''}`
      );
      return response.data as StepLogsResponse;
    },
    enabled: enabled && !!pipelineId && !!executionId && !!stepId,
    staleTime: live ? 0 : 30 * 1000,
    refetchInterval: live ? 5000 : false,
    retry: false, // 403/404 are terminal states, not transient failures
  });
}

// Step documents (P2.2) — GET .../steps/{stepId}/artifacts

/**
 * One document a step persisted. `role` says WHAT it is (output, config,
 * error…), `kind` says HOW to render it — two independent axes, so a new media
 * type never needs a new role and vice versa.
 *
 * Either `inline` (small text/JSON, delivered in the response) or `url` (a
 * short-lived presigned URL) is present, never both.
 */
export interface StepDocument {
  role: DocumentRole | string;
  /** Human label — the filename for artifacts, a role label otherwise. */
  label: string;
  kind: MediaKind;
  uri: string;
  contentType: string | null;
  sizeBytes: number;
  /** Inline payload: a parsed object for `structured`, a string for `text`. */
  inline?: unknown;
  /** Short-lived signed URL (media, or oversize text/JSON). */
  url?: string;
  expiresIn?: number;
}

export interface StepArtifactsResponse {
  executionId: string;
  stepName: string;
  attempt: number;
  /**
   * False when the step recorded documents but none of them resolve any more —
   * they aged out of the bucket lifecycle. Distinct from "produced nothing",
   * which is `retained: true` with an empty `documents` array.
   */
  retained: boolean;
  reused: boolean;
  reusedFromExecutionId: string | null;
  /** Absent documents are OMITTED, so an offered view always resolves. */
  documents: StepDocument[];
  /** Inbound graph edges — where this step's input came from. */
  upstream: Array<{ alias: string; stepName: string }>;
  /**
   * The alias other nodes use to reference this step's output
   * (`{{nodes.<alias>.output.…}}`). Null when the definition does not say.
   */
  alias?: string | null;
}

export interface UseStepArtifactsOptions {
  enabled?: boolean;
  /** Specific redrive epoch. Omit for the latest attempt. */
  attempt?: number;
  /**
   * Opt-in prefix scan for objects the node wrote but never reported. A
   * debugging affordance, not the default read path — leave it off.
   */
  discover?: boolean;
}

/**
 * Fetch every document a step persisted, each self-describing.
 *
 * The client does not need to know which documents a node type produces: it
 * renders whatever comes back. That is why there is no separate "input" fetch —
 * `input.json` is just one role in this list, present only for entry nodes.
 *
 * `staleTime` stays under the server's 5-minute signed-URL TTL so a rendered
 * <img>/<video> never holds a URL that has already expired.
 */
function stepArtifactsQuery(
  pipelineId: string | undefined,
  executionId: string | undefined,
  stepId: string | undefined,
  options: UseStepArtifactsOptions = {}
) {
  const { enabled = true, attempt, discover } = options;
  const search = new URLSearchParams();
  if (attempt !== undefined) search.set('attempt', String(attempt));
  if (discover) search.set('discover', 'true');
  const queryString = search.toString();

  return {
    queryKey: [
      ...executionKeys.detail(executionId ?? ''),
      'stepArtifacts',
      pipelineId ?? '',
      stepId ?? '',
      queryString,
    ],
    queryFn: async () => {
      const response = await api.get<ApiResponse<StepArtifactsResponse>>(
        `pipelines/${encodeURIComponent(pipelineId!)}/executions/${encodeURIComponent(
          executionId!
        )}/steps/${encodeURIComponent(stepId!)}/artifacts${queryString ? `?${queryString}` : ''}`
      );
      return response.data as StepArtifactsResponse;
    },
    enabled: enabled && !!pipelineId && !!executionId && !!stepId,
    staleTime: 4 * 60 * 1000, // < 5 min signed-URL TTL
    retry: false,
  };
}

export function useStepArtifacts(
  pipelineId: string | undefined,
  executionId: string | undefined,
  stepId: string | undefined,
  options: UseStepArtifactsOptions = {}
) {
  return useQuery(stepArtifactsQuery(pipelineId, executionId, stepId, options));
}

/**
 * Which output each conditional step left by, keyed by step name.
 *
 * The step row has a `branchTaken` field the ingest never fills, so the only
 * record of the route a run took is the branch node's own output document
 * (`source_handle`). One documents read per branch step — the same query, and
 * the same cache entry, the step inspector uses — and only for the names given,
 * so a run with no conditional step costs nothing.
 */
export function useBranchesTaken(
  pipelineId: string | undefined,
  executionId: string | undefined,
  stepNames: string[]
): Map<string, string> {
  const results = useQueries({
    queries: stepNames.map((stepName) => stepArtifactsQuery(pipelineId, executionId, stepName)),
  });
  // Keyed on the resolved handles, not on `results` (a new array every render),
  // so consumers that memoise on this map are not invalidated per render.
  const signature = results
    .map((result, index) => {
      const output = result.data?.documents.find((doc) => doc.role === 'output');
      return `${stepNames[index]}\u001f${takenHandleFromOutput(output?.inline) ?? ''}`;
    })
    .join('\u001e');
  return useMemo(() => {
    const taken = new Map<string, string>();
    for (const pair of signature.split('\u001e')) {
      const cut = pair.indexOf('\u001f');
      if (cut <= 0) continue;
      const handle = pair.slice(cut + 1);
      if (handle) taken.set(pair.slice(0, cut), handle);
    }
    return taken;
  }, [signature]);
}

// Cost attribution — GET pipelines/executions/{id}/cost

/** One priced (or deliberately unpriced) metered unit. */
export interface CostMeter {
  service: string;
  unit: string;
  quantity: number;
  /** 'measured' = the middleware observed it; 'reported' = the service said so. */
  source: 'measured' | 'reported';
  resource?: string;
  /** Null when this book has no rate — NOT zero. Zero would mean "free". */
  costUsd: number | null;
  /**
   * Present when another authority owns this spend. `'models'` = the Models
   * Service priced the call and it is in `modelInvocations`; the meter is shown
   * for the step but is NOT in `costUsd` or any total, so it is never counted twice.
   */
  ledger?: 'models';
}

/** One Models Service invocation attributed to this execution (the model ledger). */
export interface ModelInvocationCost {
  invocationId: string;
  nodeId: string | null;
  nodeRunId: string | null;
  logicalModelId: string;
  provider: string | null;
  providerModelId: string | null;
  invocationType: string | null;
  /** Null = the Models Service could not price it — NOT zero. */
  costUsd: number | null;
  unpriced: boolean;
  /** Token / unit quantities as reported; an absent key was not measured. */
  usage: Record<string, number>;
  executedAt: string | null;
}

export interface StepCost {
  stepName: string;
  attempt: number;
  status: string;
  durationMs: number | null;
  /** A reused step is metered only for its own reuse check — the saving is real. */
  reused: boolean;
  /** False = this step recorded no units at all (not "it was free"). */
  metered: boolean;
  /** False = at least one unit was unpriced, so costUsd is a lower bound. */
  complete: boolean;
  costUsd: number | null;
  meters: CostMeter[];
}

export interface ExecutionCostResponse {
  executionId: string;
  /**
   * The rates that produced every number here. Always display it: a cost figure
   * with no stated basis cannot be reproduced or challenged, and because step
   * rows store units rather than dollars, a rate correction changes this version
   * rather than silently rewriting past totals.
   */
  priceBookVersion: string;
  priceBookRegion: string;
  currency: string;
  /** Step spend (price book) + model spend (Models Service ledger). */
  totalCostUsd: number | null;
  /** The price-book half of the total; null when no step reported units. */
  stepCostUsd: number | null;
  /** The model-ledger half; null when no invocation was attributed to this run. */
  modelCostUsd: number | null;
  /** False = nothing was metered by either authority. Distinct from a total of zero. */
  metered: boolean;
  /** False = totalCostUsd is a LOWER BOUND; see unpricedServices / modelUnpricedCount. */
  complete: boolean;
  unpricedServices: Array<{ service: string; unit: string; resource?: string }>;
  modelInvocationCount: number;
  /** Invocations the Models Service could not price — each is a hole in the total. */
  modelUnpricedCount: number;
  modelInvocations: ModelInvocationCost[];
  topContributors: Array<{ stepName: string; attempt: number; costUsd: number }>;
  steps: StepCost[];
}

/**
 * Fetch the priced per-step breakdown for an execution.
 *
 * Attribution, not a bill: the figures use published on-demand rates and model
 * no Savings Plans, committed-use discounts, free tier or data transfer. They
 * answer "which step is expensive", which is the question an operator actually
 * has.
 *
 * Gate the caller on `canViewCosts` — spend is a separate capability from run
 * visibility, so this 403s for a Viewer.
 */
export function useExecutionCost(executionId: string | undefined, enabled = true) {
  return useQuery({
    queryKey: [...executionKeys.detail(executionId ?? ''), 'cost'],
    queryFn: async () => {
      const response = await api.get<ApiResponse<ExecutionCostResponse>>(
        `pipelines/executions/${encodeURIComponent(executionId!)}/cost`
      );
      return response.data as ExecutionCostResponse;
    },
    enabled: enabled && !!executionId,
    // Units are immutable once a run is terminal, and the price book changes
    // rarely — so this is cheap to hold.
    staleTime: 5 * 60 * 1000,
    retry: false,
  });
}

// Cross-step log search (P2.4) — GET .../executions/{id}/logs/search

export interface LogSearchMatch {
  /** Null when a line cannot be attributed to a step — reported, not guessed. */
  stepName: string | null;
  logStream: string;
  timestamp: string | null;
  message: string;
}

export interface LogSearchResponse {
  executionId: string;
  query: string;
  matches: LogSearchMatch[];
  matchCount: number;
  /**
   * THE field to check before rendering. `false` means the search did not
   * finish (error, cancellation, or still running past the server's bounded
   * poll) — presenting that as "no matches" would be a lie. `true` with an
   * empty `matches` array is a genuine no-result.
   */
  complete: boolean;
  logGroupsSearched: string[];
}

/**
 * Search every log group this execution's steps recorded, in one pass
 * (CloudWatch Logs Insights server-side).
 *
 * Deliberately NOT enabled by default: Insights bills per byte scanned, so this
 * runs on an explicit user action, never when a panel merely opens.
 */
export function useExecutionLogSearch(
  pipelineId: string | undefined,
  executionId: string | undefined,
  query: string,
  options: { enabled?: boolean; limit?: number } = {}
) {
  const { enabled = false, limit } = options;
  const search = new URLSearchParams({ q: query });
  if (limit !== undefined) search.set('limit', String(limit));
  const queryString = search.toString();

  return useQuery({
    queryKey: [
      ...executionKeys.detail(executionId ?? ''),
      'logSearch',
      pipelineId ?? '',
      queryString,
    ],
    queryFn: async () => {
      const response = await api.get<ApiResponse<LogSearchResponse>>(
        `pipelines/${encodeURIComponent(pipelineId!)}/executions/${encodeURIComponent(
          executionId!
        )}/logs/search?${queryString}`
      );
      return response.data as LogSearchResponse;
    },
    enabled: enabled && !!pipelineId && !!executionId && query.trim().length > 0,
    // A search result is a point-in-time answer over an append-only log; never
    // silently re-run it, because each run costs a scan.
    staleTime: 5 * 60 * 1000,
    retry: false,
  });
}

// Re-drive & Abort Actions

/**
 * Re-run: start a NEW execution linked to the original.
 * Pass `definition_choice` ('as_ran' | 'current') to pick which pipeline
 * definition the re-run uses; omit to default to the as-ran snapshot.
 */
/** Re-run response — the NEW execution's identity (linked via re_driven_from). */
export interface RetryResult {
  execution_id: string;
  execution_arn?: string;
  re_driven_from?: string;
  pipeline_id?: string;
  definition_choice?: 'as_ran' | 'current';
}

export const useRetryExecution = createFlexibleActionMutation<
  RetryResult,
  { id: string; definition_choice?: 'as_ran' | 'current' }
>({
  name: 'RetryExecution',
  basePath: 'pipelines/executions/{id}',
  action: 'retry',
  transformResponse: (response) => (response as ApiResponse<RetryResult>).data,
  invalidateKeys: (_queryClient, { id }) => [
    [...executionKeys.detail(id)],
    [...executionKeys.lists()],
  ],
});

/**
 * Resume: continue the SAME execution from its failed step via
 * native Step Functions RedriveExecution — no new execution.
 */
export const useResumeExecution = createFlexibleActionMutation<
  { execution_id: string; mode: string },
  { id: string }
>({
  name: 'ResumeExecution',
  basePath: 'pipelines/executions/{id}',
  action: 'resume',
  transformResponse: (response) =>
    (response as ApiResponse<{ execution_id: string; mode: string }>).data,
  invalidateKeys: (_queryClient, { id }) => [
    [...executionKeys.detail(id)],
    [...executionKeys.lists()],
  ],
});

/**
 * Abort: stop a RUNNING execution via native Step Functions
 * StopExecution; it transitions to `aborted` (then re-drive-eligible).
 */
export const useAbortExecution = createFlexibleActionMutation<
  { execution_id: string; status: string },
  { id: string }
>({
  name: 'AbortExecution',
  basePath: 'pipelines/executions/{id}',
  action: 'abort',
  transformResponse: (response) =>
    (response as ApiResponse<{ execution_id: string; status: string }>).data,
  invalidateKeys: (_queryClient, { id }) => [
    [...executionKeys.detail(id)],
    [...executionKeys.lists()],
  ],
});

/** Per-run result from a bulk re-drive. */
export interface BatchRetryResult {
  execution_id: string;
  status: 'succeeded' | 'failed' | 'skipped';
  new_execution_id?: string;
  error?: string;
}

export interface BatchRetryResponse {
  total: number;
  succeeded: number;
  failed: number;
  skipped: number;
  results: BatchRetryResult[];
}

/**
 * Bulk re-drive: re-run up to 100 terminal executions in one action.
 * Ineligible (non-terminal) selections are skipped with a reason server-side.
 */
export function useBatchRetryExecutions() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (executionIds: string[]) => {
      const response = await api.post<ApiResponse<BatchRetryResponse>>(
        'pipelines/executions/batch-retry',
        { execution_ids: executionIds }
      );
      return (response.data ?? response) as unknown as BatchRetryResponse;
    },
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: executionKeys.lists() });
    },
  });
}
