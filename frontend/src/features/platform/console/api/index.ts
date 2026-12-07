/**
 * Platform service console API hooks.
 *
 * Split out of the old `service-health` feature. `usePlatformHealth` and
 * `useRefreshHealth` are deliberately gone rather than moved: the aggregate
 * `GET platform/health` route they called has been deleted, because it presented two
 * hardcoded service summaries as "platform health" while saying nothing about the 22
 * domains doing the work. Platform health now lives in
 * `features/platform/observability`.
 *
 * What remains is the console itself, plus the per-service health summaries — which
 * are separate live endpoints and are shown inline beside the query box.
 */

import { useMutation, useQuery } from '@tanstack/react-query';
import { api, type ApiResponse } from '@/shared/api';
import type {
  ConsoleResult,
  NeptuneQueryRequest,
  OpenSearchQueryRequest,
  PresetTool,
  S3VectorIndexDetailResponse,
  S3VectorsIndexesResponse,
  S3VectorsQueryRequest,
  ServiceHealthSummary,
  ServiceId,
} from '../types';

const TOOLS_STALE_MS = 5 * 60_000;

/** A cluster's own state changes slowly; a minute of staleness is harmless here. */
const HEALTH_STALE_MS = 60_000;

export const platformConsoleKeys = {
  all: ['platform', 'console'] as const,
  tools: (service: ServiceId) => [...platformConsoleKeys.all, service, 'tools'] as const,
  health: (service: ServiceId) => [...platformConsoleKeys.all, service, 'health'] as const,
  s3vectorsIndexes: () => [...platformConsoleKeys.all, 's3vectors', 'indexes'] as const,
  s3vectorsIndex: (index: string) =>
    [...platformConsoleKeys.all, 's3vectors', 'index', index] as const,
};

/**
 * One backing service's health, so the operator sees a red cluster before running a
 * query against it rather than reading the resulting timeout as a query error.
 */
export function useServiceHealth(service: ServiceId) {
  return useQuery({
    queryKey: platformConsoleKeys.health(service),
    queryFn: () =>
      api
        .get<ApiResponse<ServiceHealthSummary>>(`platform/services/${service}/health`)
        .then((response) => response.data),
    staleTime: HEALTH_STALE_MS,
  });
}

/** List the preset diagnostic tools available for a service. */
export function useServiceTools(service: ServiceId) {
  return useQuery({
    queryKey: platformConsoleKeys.tools(service),
    queryFn: () =>
      api
        .get<ApiResponse<{ tools: PresetTool[] }>>(`platform/services/${service}/tools`)
        .then((response) => response.data.tools),
    staleTime: TOOLS_STALE_MS,
  });
}

/** Run a read-only preset diagnostic tool. */
export function useRunPresetTool(service: ServiceId) {
  return useMutation<
    ConsoleResult,
    Error,
    { toolId: string; parameters?: Record<string, unknown> }
  >({
    mutationFn: ({ toolId, parameters }) =>
      api
        .post<
          ApiResponse<ConsoleResult>
        >(`platform/services/${service}/tools/${toolId}`, { parameters })
        .then((response) => response.data),
  });
}

/** Execute a free-form OpenSearch REST request (read-only by default). */
export function useRunOpenSearchQuery() {
  return useMutation<ConsoleResult, Error, OpenSearchQueryRequest>({
    mutationFn: (request) =>
      api
        .post<ApiResponse<ConsoleResult>>('platform/services/opensearch/query', request)
        .then((response) => response.data),
  });
}

/** Execute a free-form Neptune openCypher query (read-only by default). */
export function useRunNeptuneQuery() {
  return useMutation<ConsoleResult, Error, NeptuneQueryRequest>({
    mutationFn: (request) =>
      api
        .post<ApiResponse<ConsoleResult>>('platform/services/neptune/query', request)
        .then((response) => response.data),
  });
}

/**
 * Every S3 Vector index in the deployment's bucket.
 *
 * A cacheable GET rather than the equivalent preset (a POST returning raw upstream
 * JSON): this is the list the panel navigates, so it is fetched on mount like any
 * other read. The bucket is never a parameter — it comes from the deployment's SSM
 * configuration server-side, so this console cannot be pointed at another bucket.
 */
export function useS3VectorIndexes() {
  return useQuery({
    queryKey: platformConsoleKeys.s3vectorsIndexes(),
    queryFn: () =>
      api
        .get<ApiResponse<S3VectorsIndexesResponse>>('platform/services/s3vectors/indexes')
        .then((response) => response.data),
    staleTime: TOOLS_STALE_MS,
  });
}

/** One index's geometry, loaded when an index is selected. */
export function useS3VectorIndexDetail(index: string | null) {
  return useQuery({
    queryKey: platformConsoleKeys.s3vectorsIndex(index ?? ''),
    queryFn: () =>
      api
        .get<
          ApiResponse<S3VectorIndexDetailResponse>
        >(`platform/services/s3vectors/indexes/${encodeURIComponent(index ?? '')}`)
        .then((response) => response.data),
    enabled: !!index,
    // Geometry is immutable for the life of an index, so this never goes stale.
    staleTime: Infinity,
  });
}

/**
 * Nearest neighbours in one S3 Vector index.
 *
 * A mutation rather than a query because it is an explicit operator action with a
 * real cost per run, and must never fire on render — the same reasoning the
 * self-test uses. The underlying `QueryVectors` call is a read.
 */
export function useRunS3VectorsQuery() {
  return useMutation<ConsoleResult, Error, S3VectorsQueryRequest>({
    mutationFn: (request) =>
      api
        .post<ApiResponse<ConsoleResult>>('platform/services/s3vectors/query', request)
        .then((response) => response.data),
  });
}
