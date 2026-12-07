/**
 * Playback API hooks — the canonical execution-state
 * document and recorded event timeline.
 *
 * Two independent reads by design (window-drift tolerance):
 *
 * - `usePlaybackState`  — GET pipelines/executions/{id}/playback/state
 * - `usePlaybackEvents` — GET pipelines/executions/{id}/playback/events
 *
 * **State-without-events and events-without-state are both legal.** A 404
 * from the state read resolves to `null` (degraded header), and an empty
 * timeline page is a normal answer — neither surface treats the other's
 * absence as an error.
 *
 * This is the single shared client path for Playback: dashboard, asset
 * detail, asset bin, and the canvas all consume these hooks so there is one
 * update point.
 */

import { useInfiniteQuery, useQuery } from '@tanstack/react-query';
import { api, ApiError } from '@/shared/api';
import type { ApiResponse } from '@/shared/api';
import { executionKeys } from './executions';

// Wire types (camelCased at the API boundary from the strict-mapped docs)

/** Projection statuses — `queued` exists only at the projection level. */
export type PlaybackStatus =
  'queued' | 'running' | 'succeeded' | 'failed' | 'timed_out' | 'aborted' | 'cached';

export type PlaybackStatusCategory =
  'queued' | 'active' | 'terminal_success' | 'terminal_failure' | 'terminal_neutral';

/** Reconciler-owned coverage verdict — absent until first verified. */
export interface PlaybackCoverage {
  /** `complete` = deterministic playback trusted through the terminal time. */
  coverage?: 'complete' | 'partial' | 'pending' | string;
  verifiedAt?: string;
  /** Recording is verified through this recorded moment. */
  verifiedThroughAt?: string;
  missingEventCount?: number;
  missingSources?: string[];
  /** Policy-derived payload availability (drill-in affordance). */
  payloadInspection?: string;
}

/** The current-state document — strict-mapped, absent fields omitted. */
export interface PlaybackStateDoc {
  tenantId: string;
  executionId: string;
  pipelineId: string;
  status: PlaybackStatus | string;
  statusCategory: PlaybackStatusCategory | string;
  isTest: boolean;
  definitionSource: 'draft' | 'published' | string;
  rootExecutionId: string;
  /** `degraded` = missing parent / cycle / depth breach — never a guess. */
  rootResolutionStatus: 'resolved' | 'degraded' | string;
  projectionRevision: number;
  calculationVersion: number;
  projectedAt: string;
  pipelineName?: string;
  pipelineVersion?: number;
  draftId?: string;
  errorCategory?: string;
  errorType?: string;
  errorMessage?: string;
  failedStateName?: string;
  correlationId?: string;
  parentExecutionId?: string;
  parentPipelineId?: string;
  reDrivenFrom?: string;
  runGroupId?: string;
  initiatedBy?: string;
  triggerRecordedAt?: string;
  startTime?: string;
  endTime?: string;
  durationSeconds?: number;
  triggerSource?: string;
  environmentSlug?: string;
  environmentId?: string;
  involvedAssets?: string[];
  /** Reconciler-owned — patched independently of the dispatcher fields. */
  playback?: PlaybackCoverage;
}

/** One canonical recorded event, in the pinned timeline order. */
export interface PlaybackEvent {
  schemaVersion: number;
  eventId: string;
  eventType: string;
  tenantId: string;
  executionId: string;
  redriveEpoch: number;
  eventProducer: string;
  factOrigin: string;
  source: string;
  /** Exact recorded moment — the timeline sort key. */
  '@timestamp': string;
  timestampSource: string;
  /** SFN history sequence; absent for non-SFN lifecycle/control events. */
  executionSequence?: number;
  stepName?: string;
  nodeInstanceId?: string;
  nodeRunId?: string;
  /** Map identity. */
  mapRunId?: string;
  chunkId?: string;
  mapIterationIndex?: number;
  mapExecutionMode?: string;
  /** Resolved at read time from the immutable map-run manifest. */
  chunkKey?: string;
  /** Approved flattened detail fields. */
  details?: Record<string, unknown>;
  [key: string]: unknown;
}

interface PlaybackEventsPage {
  items: PlaybackEvent[];
  pagination: {
    nextCursor: string | null;
    hasMore: boolean;
    pageSize?: number;
  };
}

// State document

/**
 * Fetch an execution's current-state document.
 *
 * Resolves to `null` when no state is projected (archived past the hot
 * window, or not yet written) — the caller renders a degraded header, not an
 * error. Polls while `live` so the canvas overlay tracks the run.
 */
export function usePlaybackState(executionId: string | undefined, live = false) {
  return useQuery({
    queryKey: [...executionKeys.detail(executionId ?? ''), 'playbackState'],
    queryFn: async (): Promise<PlaybackStateDoc | null> => {
      try {
        const response = await api.get<ApiResponse<PlaybackStateDoc>>(
          `pipelines/executions/${encodeURIComponent(executionId!)}/playback/state`
        );
        return response.data;
      } catch (error) {
        // State-without-events tolerance works both ways: absence is a
        // legal answer, never an error surface.
        if (error instanceof ApiError && error.status === 404) return null;
        throw error;
      }
    },
    enabled: !!executionId,
    staleTime: live ? 0 : 15 * 1000,
    refetchInterval: live ? 3000 : false,
    retry: false,
  });
}

// Event timeline

export interface PlaybackEventsOptions {
  /** Server-side event_type filter (e.g. `['map.chunk.completed']`). */
  eventTypes?: string[];
  /** Restrict the timeline to one attempt's epoch. */
  redriveEpoch?: number;
  pageSize?: number;
  /** Poll the first page while the run records (live-tail mode). */
  live?: boolean;
  enabled?: boolean;
}

/**
 * Fetch the recorded event timeline, cursor-paginated in the pinned
 * order (`@timestamp` asc, then executionSequence asc missing-first, then
 * eventId asc). An execution with no projected events returns an empty
 * page — the caller shows an empty timeline with the state header.
 */
export function usePlaybackEvents(
  executionId: string | undefined,
  options: PlaybackEventsOptions = {}
) {
  const { eventTypes, redriveEpoch, pageSize, live = false, enabled = true } = options;
  const search = new URLSearchParams();
  if (eventTypes?.length) search.set('eventTypes', eventTypes.join(','));
  if (redriveEpoch !== undefined) search.set('redriveEpoch', String(redriveEpoch));
  if (pageSize !== undefined) search.set('pageSize', String(pageSize));
  const baseQuery = search.toString();

  return useInfiniteQuery({
    queryKey: [...executionKeys.detail(executionId ?? ''), 'playbackEvents', baseQuery],
    queryFn: async ({ pageParam }): Promise<PlaybackEventsPage> => {
      const params = new URLSearchParams(baseQuery);
      if (pageParam) params.set('cursor', pageParam);
      const queryString = params.toString();
      const response = await api.get<ApiResponse<PlaybackEventsPage>>(
        `pipelines/executions/${encodeURIComponent(executionId!)}/playback/events${
          queryString ? `?${queryString}` : ''
        }`
      );
      return response.data;
    },
    initialPageParam: '',
    getNextPageParam: (lastPage) => lastPage.pagination?.nextCursor ?? undefined,
    enabled: enabled && !!executionId,
    staleTime: live ? 0 : 30 * 1000,
    refetchInterval: live ? 3000 : false,
    retry: false,
  });
}

/** Flatten an infinite events result into one ordered timeline array. */
export function flattenPlaybackEvents(
  data: { pages: PlaybackEventsPage[] } | undefined
): PlaybackEvent[] {
  return data?.pages.flatMap((page) => page.items ?? []) ?? [];
}
