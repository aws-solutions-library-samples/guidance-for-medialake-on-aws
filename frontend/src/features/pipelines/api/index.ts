/**
 * Pipeline API Hooks
 *
 * CRUD hooks via createResourceHooks factory.
 */

import { createQueryKeys, createResourceHooks, ApiError, type ApiResponse } from '@/shared/api';
import { logger } from '@/utils/logger';
import type {
  Pipeline,
  PipelineFilters,
  CreatePipelineInput,
  PipelineSaveResult,
  UpdatePipelineInput,
} from '../types';

/**
 * `PipelineFilters` plus the raw wire sort params.
 *
 * Snake_case because the route declares these two WITHOUT a camelCase alias —
 * `sortBy`/`sortOrder` are accepted and silently ignored. Declared here rather
 * than in `../types` because everything under `types/` is held to camelCase field
 * names by an architecture test; `ExecutionFilters` keeps its wire params in the
 * api module for exactly the same reason.
 *
 * Allowlisted server-side to `name | status | created_at | updated_at`, and an
 * unknown field is CLAMPED to `updated_at` rather than rejected, so these are only
 * ever set from a column that declares a `sortField`.
 */
export interface PipelineListFilters extends PipelineFilters {
  sort_by?: string;
  sort_order?: 'asc' | 'desc';
  /**
   * Trigger kinds to include, comma-separated. MULTI-value: the API ORs them, so a
   * multi-select can send every selection instead of silently dropping all but the
   * first — which is what a single-value filter behind a multi-select does.
   */
  trigger_types?: string;
  /**
   * Narrow to pipelines whose nodes were configured from this preset —
   * the reverse of the preset lineage the nodes service records forward.
   *
   * SINGLE-valued and the value is the exact `presetId@origin` pair the search
   * projection stores. The origin half is load-bearing: a preset id is unique only
   * within an origin, so a bare id would conflate a tenant copy with the system
   * preset it was copied from.
   */
  usesPreset?: string;
  /**
   * Page size for the plain (non-infinite) list read.
   *
   * The route declares it as `pageSize` (alias on a snake_case param) and defaults to
   * 20 — so a caller that needs a bounded-but-larger single page, like the bulk preset
   * upgrade planner, has to ask for it. Declared here rather than in `PipelineFilters`
   * for the same reason `sort_by` is: it is a wire param, not a domain filter.
   */
  pageSize?: number;
}

// Query Keys

export const pipelineKeys = createQueryKeys<PipelineFilters>('pipelines');

// CRUD Hooks (via factory)

const hooks = createResourceHooks<
  Pipeline,
  CreatePipelineInput,
  UpdatePipelineInput,
  PipelineListFilters
>({
  name: 'Pipeline',
  basePath: 'pipelines',
  keys: pipelineKeys,
  keyField: 'pipelineId',
  staleTime: 30 * 1000,
});

export const usePipelines = hooks.useList;
/**
 * Cursor-paginated pipelines, for the standard data grid's server mode.
 *
 * `usePipelines` (plain `useList`) reads `data.items` and drops `nextCursor` /
 * `hasMore`, so it silently showed only the backend's default first page — the
 * 21st pipeline in a tenant simply did not exist as far as the list was
 * concerned. This sends `pageSize` and follows the cursor.
 */
export const usePipelinesInfinite = hooks.useInfiniteList;
export const usePipeline = hooks.useDetail;
export const useDeletePipeline = hooks.useDelete;

import {
  useMutation,
  useQueryClient,
  type QueryClient,
  type UseMutationOptions,
} from '@tanstack/react-query';
import { api, patchEntityInLists, scheduleListReconcile } from '@/shared/api';

// Save mutations (not the factory's: E31)
//
// A save returns its outcome (PipelineSaveResult), not the record. The factory's
// create/update typed that result as `Pipeline` and wrote it into the detail cache,
// so after every save the cached record had no `configuration.settings` and the
// canvas's next save, which carries the persisted settings forward, sent none.

/** Merge a save's version and status into the cached record, then refetch it. */
function applySaveResult(queryClient: QueryClient, result: PipelineSaveResult): void {
  const key = pipelineKeys.detail(result.pipelineId);
  const cached = queryClient.getQueryData<Pipeline>(key);
  if (cached) {
    queryClient.setQueryData<Pipeline>(key, {
      ...cached,
      currentVersion: result.currentVersion ?? cached.currentVersion,
      deployedVersion: result.deployedVersion ?? cached.deployedVersion ?? null,
      status: result.status ?? cached.status,
    });
  }
  queryClient.invalidateQueries({ queryKey: key });
  scheduleListReconcile(queryClient, pipelineKeys.lists());
}

function asSaveResult(data: unknown): PipelineSaveResult {
  return data as PipelineSaveResult;
}

type SaveContext = { previous?: Pipeline };

/** Create a pipeline (`POST /pipelines`). */
export function useCreatePipeline(
  options?: UseMutationOptions<PipelineSaveResult, ApiError, CreatePipelineInput>
) {
  const queryClient = useQueryClient();
  const { onSuccess, onError, ...rest } = options ?? {};
  return useMutation<PipelineSaveResult, ApiError, CreatePipelineInput>({
    ...rest,
    mutationFn: async (data) => {
      try {
        const response = await api.post<ApiResponse<unknown>>('pipelines', data);
        return asSaveResult(response.data);
      } catch (error) {
        throw ApiError.fromUnknown(error);
      }
    },
    onSuccess: (...args) => {
      const [result] = args;
      if (result?.pipelineId) applySaveResult(queryClient, result);
      else queryClient.invalidateQueries({ queryKey: pipelineKeys.lists() });
      logger.info('[Pipeline] Created', { id: result?.pipelineId });
      onSuccess?.(...args);
    },
    onError: (...args) => {
      const [error] = args;
      logger.error('[Pipeline] Create failed', { code: error.code, message: error.message });
      onError?.(...args);
    },
  });
}

/** Update a pipeline (`PATCH /pipelines/{id}`). */
export function useUpdatePipeline(
  options?: Omit<
    UseMutationOptions<
      PipelineSaveResult,
      ApiError,
      { id: string; data: UpdatePipelineInput },
      SaveContext
    >,
    'onMutate'
  > & {
    /** Runs after the optimistic name and description patch; its result is ignored. */
    onMutate?: (variables: { id: string; data: UpdatePipelineInput }) => unknown;
  }
) {
  const queryClient = useQueryClient();
  const { onSuccess, onError, onMutate, ...rest } = options ?? {};
  return useMutation<
    PipelineSaveResult,
    ApiError,
    { id: string; data: UpdatePipelineInput },
    SaveContext
  >({
    ...rest,
    mutationFn: async ({ id, data }) => {
      try {
        const response = await api.patch<ApiResponse<unknown>>(`pipelines/${id}`, data);
        return asSaveResult(response.data);
      } catch (error) {
        throw ApiError.fromUnknown(error);
      }
    },
    // A rename shows in the header and the list before the save settles: name and
    // description are patched in place, and restored if the save fails.
    onMutate: async (variables) => {
      const key = pipelineKeys.detail(variables.id);
      const previous = queryClient.getQueryData<Pipeline>(key);
      const patch: Partial<Pipeline> = {};
      if (variables.data.name !== undefined) patch.name = variables.data.name;
      if (variables.data.description !== undefined) patch.description = variables.data.description;
      if (Object.keys(patch).length > 0) {
        if (previous) queryClient.setQueryData<Pipeline>(key, { ...previous, ...patch });
        patchEntityInLists<Pipeline>(
          queryClient,
          pipelineKeys.lists(),
          variables.id,
          patch,
          'pipelineId'
        );
      }
      await onMutate?.(variables);
      return { previous };
    },
    onSuccess: (...args) => {
      const [result, variables] = args;
      applySaveResult(queryClient, { ...result, pipelineId: result?.pipelineId ?? variables.id });
      logger.info('[Pipeline] Updated', { id: variables.id });
      onSuccess?.(...args);
    },
    onError: (...args) => {
      const [error, variables, context] = args;
      if (context?.previous)
        queryClient.setQueryData(pipelineKeys.detail(variables.id), context.previous);
      scheduleListReconcile(queryClient, pipelineKeys.lists());
      logger.error('[Pipeline] Update failed', {
        id: variables.id,
        code: error.code,
        message: error.message,
      });
      onError?.(...args);
    },
  });
}

// Deploy Mutation (not part of CRUD factory)

/**
 * Trigger deployment of an existing pipeline.
 * Calls POST /pipelines/{id}/deploy which async-invokes the Deploy Lambda.
 * Returns 202 Accepted with a version_token for polling.
 */
export function useDeployPipeline() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async (pipelineId: string) => {
      const response = await api.post<{ data: { versionToken: string } }>(
        `pipelines/${pipelineId}/deploy`
      );
      return response.data;
    },
    onSuccess: (_data, pipelineId) => {
      queryClient.invalidateQueries({ queryKey: pipelineKeys.detail(pipelineId) });
      queryClient.invalidateQueries({ queryKey: pipelineKeys.lists() });
    },
  });
}

/**
 * Apply an enable/disable result to the caches.
 *
 * The pipelines LIST is served from the search projection, which the indexer
 * updates asynchronously. An immediate `invalidateQueries` therefore races that
 * projection and refetches the pre-toggle `active` value, so the row snapped
 * back to its old state (and the button back to its old label) and stayed there
 * until a full page reload — on a control that gates ingest, that reads as
 * "the action failed" and invites a duplicate click.
 *
 * So: write the AUTHORITATIVE value the API just confirmed into the cached rows,
 * then reconcile after the projection SLA instead of racing it. Detail is
 * invalidated directly because it is read from the source of truth, not the
 * projection.
 *
 * `expectedActive` is the value this hook requested; the server's response is
 * preferred when present so the cache never disagrees with what was persisted.
 */
function applyToggleResult(
  queryClient: QueryClient,
  pipelineId: string,
  data: { active?: boolean } | undefined,
  expectedActive: boolean
): void {
  const active = data?.active ?? expectedActive;
  patchEntityInLists<Pipeline>(
    queryClient,
    pipelineKeys.lists(),
    pipelineId,
    { active } as Partial<Pipeline>,
    'pipelineId'
  );
  queryClient.invalidateQueries({ queryKey: pipelineKeys.detail(pipelineId) });
  scheduleListReconcile(queryClient, pipelineKeys.lists());
}

/**
 * Disable event processing for a pipeline (events buffer on SQS while disabled).
 * Calls POST /pipelines/{id}/disable.
 */
export function useDisablePipeline() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async (pipelineId: string) => {
      const response = await api.post<{ data: { active: boolean } }>(
        `pipelines/${pipelineId}/disable`
      );
      return response.data;
    },
    onSuccess: (data, pipelineId) => applyToggleResult(queryClient, pipelineId, data, false),
  });
}

/**
 * Enable event processing for a pipeline (resumes consuming buffered SQS events).
 * Calls POST /pipelines/{id}/enable.
 */
export function useEnablePipeline() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async (pipelineId: string) => {
      const response = await api.post<{ data: { active: boolean } }>(
        `pipelines/${pipelineId}/enable`
      );
      return response.data;
    },
    onSuccess: (data, pipelineId) => applyToggleResult(queryClient, pipelineId, data, true),
  });
}
