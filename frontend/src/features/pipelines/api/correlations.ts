/**
 * Correlation view API — one run chain's executions as a graph, its cost, and the
 * run chains one asset took part in (news-persona decomposition, E-4 / E-5).
 *
 * Every shape here is a claim with its qualifications attached, because the
 * server refuses to guess:
 *
 * - an edge exists only where a run's cause RESOLVED to another run in the set;
 *   `unresolvedEdges` says how many it knew of and could not draw;
 * - `graphComplete` is "nothing truncated, nothing unresolved, nothing dangling",
 *   and `final` is a separate claim ("every run is terminal");
 * - cost carries `complete` / `amountIsLowerBound` / `modelCoverage` /
 *   `missingExecutionCount` — a number without those is a number that lies.
 *
 * Realtime: `useCorrelationLive` subscribes to `executions:correlation:{id}`. The
 * frame does NOT carry a snapshot revision (the publisher sees one event, not the
 * set), so the hook refetches and lets React Query's structural sharing absorb an
 * unchanged `snapshotRevision`.
 */

import { useCallback, useMemo, useRef } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { api, type ApiResponse } from '@/shared/api';
import { DEGRADED_POLL_MS, useRealtimeChannel, type LiveStatus } from '@/shared/realtime';
import { executionKeys } from './executions';
import type { CauseResolution, CorrelationQuality } from '../types';

// Types — GET pipelines/executions/correlations/{id}

export type CorrelationEdgeKind = 'cause' | 'spawn';

export interface CorrelationNode {
  executionId: string;
  pipelineId: string | null;
  pipelineName: string | null;
  pipelineVersion: number | null;
  status: string;
  statusCategory: string | null;
  startTime: number | null;
  endTime: number | null;
  durationSeconds: number | null;
  errorType: string | null;
  triggerSource: string | null;
  triggerDetailType: string | null;
  correlationQuality: CorrelationQuality | null;
  causeResolution: CauseResolution;
  causeExecutionId: string | null;
  causeNodeRunId: string | null;
  triggerDepth: number | null;
  rootExecutionId: string | null;
  parentExecutionId: string | null;
  environmentSlug: string | null;
  isTest: boolean | null;
  /** Name of the file the run worked on, when the run recorded one. */
  subjectName?: string | null;
}

export interface CorrelationEdge {
  fromExecutionId: string;
  toExecutionId: string;
  kind: CorrelationEdgeKind;
  /** The node run in `from` whose event started `to` — a cause edge's provenance. */
  viaNodeRunId: string | null;
  triggerDetailType: string | null;
}

export interface CorrelationCounts {
  executions: number;
  edges: number;
  terminal: number;
  byStatus: Record<string, number>;
  byStatusCategory: Record<string, number>;
}

export interface CorrelationGraph {
  correlationId: string;
  /** Changes whenever any node's status / end / cause changes. Compare, don't parse. */
  snapshotRevision: string;
  nodes: CorrelationNode[];
  edges: CorrelationEdge[];
  /** Executions with no drawn incoming edge — where the run chain starts, as far as it is known. */
  roots: string[];
  counts: CorrelationCounts;
  /** Edges the server knew existed and could not draw (unresolved + dangling). */
  unresolvedEdges: number;
  /** Resolved causes whose execution is not in the set — never drawn as a phantom. */
  danglingCauses: Array<{ executionId: string; causeExecutionId: string }>;
  truncated: boolean;
  graphComplete: boolean;
  /** Every run terminal: the graph will not change on its own. */
  final: boolean;
}

// Types — GET pipelines/executions/correlations/{id}/cost

export type ModelCoverage = 'complete' | 'pending' | 'ledger_gap';

export interface CorrelationExecutionCost {
  executionId: string;
  pipelineId: string | null;
  pipelineName: string | null;
  status: string | null;
  totalCostUsd: number | null;
  stepCostUsd: number | null;
  modelCostUsd: number | null;
  metered: boolean;
  complete: boolean;
  modelInvocationCount: number;
  modelUnpricedCount: number;
}

export interface CorrelationCost {
  correlationId: string;
  priceBookVersion: string;
  priceBookRegion: string;
  currency: string;
  asOf: string;
  /** step + model across every execution; null when nothing anywhere was metered. */
  totalCostUsd: number | null;
  stepCostUsd: number | null;
  modelCostUsd: number | null;
  /** OR across executions and authorities. */
  meteredAny: boolean;
  /** AND across executions AND authorities AND nothing missing or truncated. */
  complete: boolean;
  amountIsLowerBound: boolean;
  unpricedServices: Array<{ service: string; unit: string; resource?: string }>;
  modelInvocationCount: number;
  modelUnpricedCount: number;
  modelCoverage: ModelCoverage;
  executionCount: number;
  /** Executions in the run chain whose rows could not be read — a gap, never $0. */
  missingExecutionCount: number;
  missingExecutionIds: string[];
  truncated: boolean;
  /** Every run terminal and coverage complete: the figure will not move. */
  final: boolean;
  executions: CorrelationExecutionCost[];
}

// Types — GET pipelines/executions/by-asset/{assetId}/correlations

export interface AssetCorrelationLine {
  correlationId: string;
  snapshotRevision: string;
  executionCount: number;
  byStatus: Record<string, number>;
  byStatusCategory: Record<string, number>;
  terminalCount: number;
  pipelineNames: string[];
  rootExecutionIds: string[];
  firstStartTime: number | null;
  lastEndTime: number | null;
  unresolvedEdges: number;
  graphComplete: boolean;
  final: boolean;
}

export interface AssetCorrelations {
  assetId: string;
  correlations: AssetCorrelationLine[];
  correlationCount: number;
  uncorrelatedExecutionCount: number;
  executionCount: number;
  truncated: boolean;
}

// Query keys — under the executions namespace so a correlation is invalidated
// alongside the runs it is made of, but NOT under `lists()`: the tenant-wide
// executions socket sweeps `lists()` on every status change, and a graph read is
// heavier than a list page.

export const correlationKeys = {
  all: () => executionKeys.custom('correlations'),
  graph: (correlationId: string) => executionKeys.custom('correlations', correlationId, 'graph'),
  cost: (correlationId: string) => executionKeys.custom('correlations', correlationId, 'cost'),
  byAsset: (assetId: string) => executionKeys.custom('correlations', 'by-asset', assetId),
} as const;

/** A graph is re-read when its channel says so; 15s covers a missed frame. */
const CORRELATION_STALE_TIME_MS = 15 * 1000;

// Hooks

export function useCorrelationGraph(correlationId: string | undefined, enabled = true) {
  return useQuery({
    queryKey: correlationKeys.graph(correlationId ?? ''),
    queryFn: async () => {
      const response = await api.get<ApiResponse<CorrelationGraph>>(
        `pipelines/executions/correlations/${encodeURIComponent(correlationId!)}`
      );
      return response.data as CorrelationGraph;
    },
    enabled: enabled && !!correlationId,
    staleTime: CORRELATION_STALE_TIME_MS,
  });
}

/**
 * The run chain's cost. Gate the caller on `canViewCosts` — spend is its own capability
 * (`pipelines.costs:read`), so this 403s for a Viewer.
 */
export function useCorrelationCost(correlationId: string | undefined, enabled = true) {
  return useQuery({
    queryKey: correlationKeys.cost(correlationId ?? ''),
    queryFn: async () => {
      const response = await api.get<ApiResponse<CorrelationCost>>(
        `pipelines/executions/correlations/${encodeURIComponent(correlationId!)}/cost`
      );
      return response.data as CorrelationCost;
    },
    enabled: enabled && !!correlationId,
    staleTime: CORRELATION_STALE_TIME_MS,
  });
}

/** The run chains an asset took part in — the asset page's server-side summary. */
export function useAssetCorrelations(assetId: string | undefined, enabled = true) {
  return useQuery({
    queryKey: correlationKeys.byAsset(assetId ?? ''),
    queryFn: async () => {
      const response = await api.get<ApiResponse<AssetCorrelations>>(
        `pipelines/executions/by-asset/${encodeURIComponent(assetId!)}/correlations`
      );
      return response.data as AssetCorrelations;
    },
    enabled: enabled && !!assetId,
    staleTime: CORRELATION_STALE_TIME_MS,
  });
}

// Realtime

/** Coalesce a burst of frames (a fan-out starting N consumers) into one refetch. */
const RECONCILE_DEBOUNCE_MS = 400;

export interface CorrelationLiveResult {
  isLive: boolean;
  status: LiveStatus;
  /** True while the socket is down and callers should fall back to polling. */
  refetching: boolean;
  showPausedIndicator: boolean;
}

/**
 * Subscribe to `executions:correlation:{id}` and refetch the graph and cost when
 * any run in the run chain moves. Reconciles from REST on (re)connect: the socket is
 * a hint, the server is the authority.
 */
export function useCorrelationLive(
  correlationId: string | null | undefined
): CorrelationLiveResult {
  const queryClient = useQueryClient();
  const channel = correlationId ? `executions:correlation:${correlationId}` : null;
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);

  const invalidate = useCallback(() => {
    if (!correlationId) return;
    void queryClient.invalidateQueries({ queryKey: correlationKeys.graph(correlationId) });
    void queryClient.invalidateQueries({ queryKey: correlationKeys.cost(correlationId) });
  }, [correlationId, queryClient]);

  const onMessage = useCallback(() => {
    if (timer.current) clearTimeout(timer.current);
    timer.current = setTimeout(() => {
      timer.current = null;
      invalidate();
    }, RECONCILE_DEBOUNCE_MS);
  }, [invalidate]);

  const { isLive, status, refetching, showPausedIndicator } = useRealtimeChannel(channel, {
    messageTypes: ['execution.status', 'execution.step'],
    onMessage,
    onResubscribe: invalidate,
    // No socket (a private deployment): the run chain still moves on its own.
    pollWhileDegradedMs: DEGRADED_POLL_MS,
  });

  return useMemo(
    () => ({ isLive, status, refetching, showPausedIndicator }),
    [isLive, status, refetching, showPausedIndicator]
  );
}
