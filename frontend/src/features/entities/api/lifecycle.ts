/**
 * Entity Activity, Trash and purge API hooks.
 *
 * - `GET  /entities/{id}/activity`            → {@link useEntityActivity}
 * - `GET  /entities/trash`                    → {@link useEntityTrash}
 * - `POST /entities/{id}/restore`             → {@link useRestoreEntities}
 * - `POST /entities/{id}/purge`               → {@link usePurgeEntities}
 * - `GET  /entities/{id}/purge`               → {@link usePurgeJob}
 * - `POST /entities/trash/empty/preview|...`  → {@link useEmptyTrashPreview}, {@link useEmptyTrash}
 *
 * Restore and permanent delete are per entity on the wire; the multi-select actions
 * here run them one after another and report each outcome, so a partial failure can
 * name the entities it affected.
 */

import {
  keepPreviousData,
  useInfiniteQuery,
  useMutation,
  useQuery,
  useQueryClient,
} from '@tanstack/react-query';
import { api, ApiError, type ApiResponse } from '@/shared/api';
import { logger } from '@/utils/logger';
import { entityKeys, markEntitiesRemoved, toEntity, type RawEntityListItem } from './index';
import { forgetRemovals } from './recentlyRemoved';
import type { Entity } from '../types';

/** Error codes the Entity Service names for these routes. */
export const ENTITY_LIFECYCLE_ERRORS = {
  ACTIVITY_UNAVAILABLE: 'ACTIVITY_UNAVAILABLE',
  NOT_IN_TRASH: 'NOT_IN_TRASH',
  ENTITY_PURGING: 'ENTITY_PURGING',
  ENTITY_TYPE_UNAVAILABLE: 'ENTITY_TYPE_UNAVAILABLE',
  TRASH_CHANGED: 'TRASH_CHANGED',
} as const;

export function errorCode(error: unknown): string | null {
  return ApiError.isApiError(error) ? String(error.code) : null;
}

/** Whether `error` is the entity list's `503 SEARCH_UNAVAILABLE` (the index cannot answer). */
export function isSearchUnavailable(error: unknown): boolean {
  return errorCode(error) === 'SEARCH_UNAVAILABLE';
}

// ---------------------------------------------------------------------------
// Activity
// ---------------------------------------------------------------------------

export type ActivityActorType = 'user' | 'pipeline' | 'agent' | 'api_key' | 'service' | 'system';

/** One related object on a row. A placeholder is something the caller may not see. */
export interface ActivityRelated {
  kind: 'entity' | 'asset' | string;
  id?: string;
  role?: string;
  name?: string;
  placeholder?: boolean;
}

/** One Activity row, as `activity_view` renders it (camelCase). */
export interface ActivityItem {
  activityId: string;
  operationId: string;
  entityId: string;
  kind: string;
  role: 'primary' | 'mirror';
  occurredAt: string;
  actor: { type: ActivityActorType | string; id: string };
  provenance?: {
    writerRun?: {
      executionId?: string;
      pipeline?: { id?: string; nameAtWrite?: string };
      node?: { id?: string; nameAtWrite?: string };
    };
    agentRun?: { agent?: { id?: string; nameAtWrite?: string } };
  };
  coreVersion?: number;
  fromVersion?: number;
  toVersion?: number;
  changedFields?: string[];
  namespace?: string;
  batchId?: string;
  batchSequence?: number;
  runId?: string;
  related?: ActivityRelated[];
  details?: Record<string, unknown>;
  /**
   * Set on a row the page inserted from the caller's own write before the Activity
   * projection has indexed it (a subtle "syncing" marker).
   */
  pending?: boolean;
}

export interface ActivityGroupSummaries {
  total?: number;
  runs?: { runId: string; count: number }[];
  batches?: { batchId: string; count: number }[];
  kinds?: { kind: string; count: number }[];
}

export interface ActivityPage {
  items: ActivityItem[];
  nextCursor: string | null;
  groupSummaries?: ActivityGroupSummaries;
}

export interface ActivityFilters {
  /** Activity kinds, any of. */
  kind?: string[];
  actorType?: string;
  runId?: string;
  batchId?: string;
  from?: string;
  to?: string;
}

export const ACTIVITY_PAGE_SIZE = 50;

function activityParams(filters: ActivityFilters, cursor: string | null): Record<string, string> {
  const params: Record<string, string> = { pageSize: String(ACTIVITY_PAGE_SIZE) };
  if (filters.kind?.length) params.kind = [...filters.kind].sort().join(',');
  for (const name of ['actorType', 'runId', 'batchId', 'from', 'to'] as const) {
    const value = filters[name];
    if (value) params[name] = value;
  }
  if (cursor) params.cursor = cursor;
  return params;
}

/**
 * The entity's Activity, newest first, one page of 50 at a time.
 *
 * Disabled until `enabled` (the panel is open), so a page open never reads it.
 * `503 ACTIVITY_UNAVAILABLE` is not retried here: the panel offers Retry.
 */
export function useEntityActivity(
  entityId: string,
  filters: ActivityFilters,
  { enabled = true }: { enabled?: boolean } = {}
) {
  return useInfiniteQuery<ActivityPage>({
    queryKey: entityKeys.custom(
      'activity',
      entityId,
      JSON.stringify(activityParams(filters, null))
    ),
    enabled: enabled && entityId !== '',
    initialPageParam: null as string | null,
    queryFn: ({ pageParam }) => fetchActivityPage(entityId, filters, pageParam as string | null),
    getNextPageParam: (last) => last.nextCursor ?? undefined,
    retry: false,
    staleTime: 10 * 1000,
  });
}

/** Fetch one raw Activity page; shared by the hook and the deep-link load-around. */
export async function fetchActivityPage(
  entityId: string,
  filters: ActivityFilters,
  cursor: string | null
): Promise<ActivityPage> {
  const response = await api.get<ApiResponse<ActivityPage>>(`entities/${entityId}/activity`, {
    searchParams: activityParams(filters, cursor),
  });
  return response.data;
}

/** One field-level change from `GET /entities/{id}/versions/diff` (core versions only). */
export interface CoreVersionDiff {
  entityId: string;
  fromVersion: number;
  toVersion: number;
  changes: {
    field: string;
    change: 'added' | 'removed' | 'modified';
    oldValue?: unknown;
    newValue?: unknown;
  }[];
}

/** The before/after values of one core update, read when its row is expanded. */
export function useCoreVersionDiff(
  entityId: string,
  from: number | undefined,
  to: number | undefined,
  { enabled = true }: { enabled?: boolean } = {}
) {
  return useQuery<CoreVersionDiff>({
    queryKey: entityKeys.custom('core-diff', entityId, String(from ?? ''), String(to ?? '')),
    enabled: enabled && entityId !== '' && from !== undefined && to !== undefined,
    queryFn: async () =>
      (
        await api.get<ApiResponse<CoreVersionDiff>>(`entities/${entityId}/versions/diff`, {
          searchParams: { from: String(from), to: String(to) },
        })
      ).data,
    retry: false,
    staleTime: 60 * 1000,
  });
}

// ---------------------------------------------------------------------------
// Trash
// ---------------------------------------------------------------------------

export interface TrashPage {
  items: Entity[];
  nextCursor: string | null;
}

export const trashKey = () => entityKeys.custom('trash');

/**
 * Trash, soonest purge first. Read from the Trash index, so it is never stale.
 *
 * `q` is the name search, done by the server (`GET /entities/trash?q=`): the Trash index
 * pages by cursor, so filtering only the loaded rows would miss matches on later pages.
 * Blank or whitespace-only `q` is not sent. The previous result stays on screen while a
 * new search loads.
 */
export function useEntityTrash({ enabled = true, q = '' }: { enabled?: boolean; q?: string } = {}) {
  const query = q.trim();
  return useInfiniteQuery<TrashPage>({
    queryKey: [...trashKey(), query],
    enabled,
    placeholderData: keepPreviousData,
    initialPageParam: null as string | null,
    queryFn: async ({ pageParam }) => {
      const response = await api.get<
        ApiResponse<{ items: RawEntityListItem[]; nextCursor: string | null }>
      >('entities/trash', {
        searchParams: {
          pageSize: '100',
          ...(query ? { q: query } : {}),
          ...(pageParam ? { cursor: String(pageParam) } : {}),
        },
      });
      return { items: response.data.items.map(toEntity), nextCursor: response.data.nextCursor };
    },
    getNextPageParam: (last) => last.nextCursor ?? undefined,
    retry: false,
  });
}

/** One entity's outcome in a multi-select Trash action. */
export interface TrashActionOutcome {
  entityId: string;
  ok: boolean;
  code?: string;
  message?: string;
}

async function eachInOrder(
  ids: readonly string[],
  run: (id: string) => Promise<unknown>
): Promise<TrashActionOutcome[]> {
  const outcomes: TrashActionOutcome[] = [];
  for (const entityId of ids) {
    try {
      await run(entityId);
      outcomes.push({ entityId, ok: true });
    } catch (error) {
      outcomes.push({
        entityId,
        ok: false,
        code: errorCode(error) ?? undefined,
        message: error instanceof Error ? error.message : String(error),
      });
    }
  }
  return outcomes;
}

/**
 * When to read browse again after a restore. Browse reads the search projection, which
 * re-adds a restored entity a few seconds after the write: the immediate re-read still
 * missed it, so the count stayed one short until the next refresh (after Undo).
 */
export const RESTORE_RECHECK_MS = [3_000, 10_000] as const;

function useInvalidateLifecycle() {
  const queryClient = useQueryClient();
  return (ids: readonly string[], change?: 'removed' | 'restored') => {
    if (change === 'removed') markEntitiesRemoved(queryClient, ids);
    if (change === 'restored') {
      forgetRemovals(ids);
      for (const delay of RESTORE_RECHECK_MS) {
        setTimeout(() => {
          void queryClient.invalidateQueries({ queryKey: entityKeys.lists() });
          void queryClient.invalidateQueries({ queryKey: entityKeys.custom('facets') });
        }, delay);
      }
    }
    void queryClient.invalidateQueries({ queryKey: trashKey() });
    void queryClient.invalidateQueries({ queryKey: entityKeys.lists() });
    void queryClient.invalidateQueries({ queryKey: entityKeys.custom('facets') });
    for (const id of ids) {
      void queryClient.invalidateQueries({ queryKey: entityKeys.detail(id) });
      void queryClient.invalidateQueries({ queryKey: entityKeys.custom('activity', id) });
    }
  };
}

/** Restore Trash entries, one request each; every outcome is reported. */
export function useRestoreEntities() {
  const invalidate = useInvalidateLifecycle();
  return useMutation<TrashActionOutcome[], Error, readonly string[]>({
    mutationFn: (ids) =>
      eachInOrder(ids, (id) => api.post<ApiResponse<RawEntityListItem>>(`entities/${id}/restore`)),
    onSettled: (_data, _error, ids) => invalidate(ids, 'restored'),
    onError: (error) => logger.error('[Entity] Restore failed', { message: error.message }),
  });
}

/** Permanently delete Trash entries. Each request starts a purge and returns at once. */
export function usePurgeEntities() {
  const invalidate = useInvalidateLifecycle();
  return useMutation<TrashActionOutcome[], Error, readonly string[]>({
    mutationFn: (ids) => eachInOrder(ids, (id) => api.post(`entities/${id}/purge`)),
    onSettled: (_data, _error, ids) => invalidate(ids),
  });
}

export interface PurgeJob {
  entityId: string;
  reason: 'trash_expired' | 'permanent_delete' | 'empty_trash' | 'erasure' | string;
  status: 'in_progress' | 'completed' | string;
  completedSteps: string[];
  stepCounts: Record<string, number>;
  startedAt?: string;
  /** Last checkpoint. A running job checkpoints after every step. */
  updatedAt?: string;
  completedAt?: string;
}

/** A running purge with no checkpoint for this long is stalled (the stuck alarm's default). */
export const PURGE_STALLED_MS = 60 * 60 * 1000;

export function isPurgeStalled(job: PurgeJob, now: number): boolean {
  if (job.status === 'completed' || !job.updatedAt) return false;
  const last = new Date(job.updatedAt).getTime();
  return !Number.isNaN(last) && now - last > PURGE_STALLED_MS;
}

/** A purge job, polled while it runs. Needs `entities:purge`; a 404 means there is none. */
export function usePurgeJob(entityId: string, { enabled = true }: { enabled?: boolean } = {}) {
  return useQuery<PurgeJob>({
    queryKey: entityKeys.custom('purge', entityId),
    enabled: enabled && entityId !== '',
    queryFn: async () => (await api.get<ApiResponse<PurgeJob>>(`entities/${entityId}/purge`)).data,
    retry: false,
    refetchInterval: (query) => (query.state.data?.status === 'completed' ? false : 5000),
  });
}

export interface EmptyTrashPreview {
  count: number;
  token: string | null;
  expiresAt: number;
  /** When the preview counted Trash (ISO). The token covers exactly those entries. */
  asOf?: string | null;
  /** The furthest scheduled purge among them (ISO). Not the snapshot time. */
  latestPurgeAt?: string | null;
}

export function useEmptyTrashPreview() {
  return useMutation<EmptyTrashPreview, Error, void>({
    mutationFn: async () =>
      (await api.post<ApiResponse<EmptyTrashPreview>>('entities/trash/empty/preview')).data,
  });
}

/** Execute a preview. `409 TRASH_CHANGED` means Trash moved since; preview again. */
export function useEmptyTrash() {
  const invalidate = useInvalidateLifecycle();
  return useMutation<{ count: number }, Error, string>({
    mutationFn: async (token) =>
      (await api.post<ApiResponse<{ count: number }>>('entities/trash/empty', { token })).data,
    onSettled: () => invalidate([]),
  });
}

/** Erase an entity now (bypasses Trash, cannot be undone). `confirmName` must match its name. */
export function useEraseEntity(entityId: string) {
  const invalidate = useInvalidateLifecycle();
  return useMutation<PurgeJob, Error, string>({
    mutationFn: async (confirmName) =>
      (await api.post<ApiResponse<PurgeJob>>(`entities/${entityId}/erase`, { confirmName })).data,
    onSuccess: () => invalidate([entityId], 'removed'),
    onError: () => invalidate([entityId]),
  });
}
