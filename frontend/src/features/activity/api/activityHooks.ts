/**
 * Activity API hooks.
 *
 * Thin React Query wrappers over the activity API (`/activity`):
 *   - useActivityEvents(filters)   GET /activity          (cursor pagination)
 *   - useActivityFacets(filters)   GET /activity/facets   (filter dropdowns)
 *   - useStartActivityExport()     POST /activity/export  (async job)
 *   - useActivityExportJob(jobId)  GET /activity/export/:jobId (poll)
 *
 * Every event carries the emitter-declared semantics (actor/action/resource/
 * severity) flattened to top-level fields; authorization decisions are excluded
 * server-side unless `includeAuthDecisions` is set (the Authorization decisions
 * tab). Platform admins holding `platform.activity` may set `platformScope`
 * for a cross-tenant view or narrow to one `tenantId`.
 */

import { useInfiniteQuery, useMutation, useQuery, type InfiniteData } from '@tanstack/react-query';
import { api } from '@/shared/api';
import type { ApiError, ApiListResponse, ApiResponse } from '@/shared/api';

/** Severity levels of the activity stream (four, mirroring the backend). */
export type ActivitySeverity = 'info' | 'warning' | 'error' | 'critical';

/** A single activity event as returned by `GET /activity`. */
export interface ActivityEvent {
  eventId: string;
  tenantId: string;
  /** Emitting domain, e.g. "media-lake.tenants". */
  source: string;
  /** Event name, e.g. "TenantUpdated". */
  detailType: string;
  timestamp: string;
  /** Emitter-declared semantics (absent on legacy un-annotated events). */
  actorId?: string | null;
  actorType?: 'user' | 'service' | 'api_key' | 'system' | null;
  actorLabel?: string | null;
  actionType?: string | null;
  resourceType?: string | null;
  resourceId?: string | null;
  resourceLabel?: string | null;
  severity?: ActivitySeverity | null;
  summary?: string | null;
  /** Arbitrary structured payload for the event. */
  detail: Record<string, unknown>;
}

/** Filter/query inputs shared by the list, facets and export. All optional. */
export interface ActivityFilters {
  eventType?: string;
  source?: string;
  actorId?: string;
  actorType?: string;
  actionType?: string;
  resourceType?: string;
  resourceId?: string;
  severity?: ActivitySeverity | '';
  /** Free-text match against the event's summary line. */
  q?: string;
  createdAfter?: string;
  createdBefore?: string;
  /** Show AuthorizationDecision events (excluded server-side by default). */
  includeAuthDecisions?: boolean;
  /** Platform admins only: request a cross-tenant view. */
  platformScope?: boolean;
  /** Platform admins only: narrow the cross-tenant view to one tenant. */
  tenantId?: string;
}

/** One facet bucket (`GET /activity/facets`). */
export interface ActivityFacetBucket {
  value: string;
  count: number;
  /** Actor facet only: the display label recorded at emit time. */
  label?: string | null;
  actorType?: string | null;
}

export interface ActivityFacets {
  actionType: ActivityFacetBucket[];
  resourceType: ActivityFacetBucket[];
  severity: ActivityFacetBucket[];
  source: ActivityFacetBucket[];
  detailType: ActivityFacetBucket[];
  actorId: ActivityFacetBucket[];
}

export type ActivityExportFormat = 'csv' | 'ndjson';

export interface ActivityExportJob {
  jobId: string;
  status: 'pending' | 'running' | 'complete' | 'failed';
  format: string;
  requestedAt: string;
  rowCount?: number | null;
  truncated?: boolean | null;
  error?: string | null;
  downloadUrl?: string | null;
}

/** Default page size for the activity list (server clamps to 1-100). */
const DEFAULT_PAGE_SIZE = 25;

export const activityKeys = {
  all: ['activity'] as const,
  list: (filters: ActivityFilters) => ['activity', 'list', filters] as const,
  facets: (filters: ActivityFilters) => ['activity', 'facets', filters] as const,
  exportJob: (jobId: string) => ['activity', 'export', jobId] as const,
};

function appendFilters(params: URLSearchParams, filters: ActivityFilters): void {
  if (filters.eventType) params.set('eventType', filters.eventType);
  if (filters.source) params.set('source', filters.source);
  if (filters.actorId) params.set('actorId', filters.actorId);
  if (filters.actorType) params.set('actorType', filters.actorType);
  if (filters.actionType) params.set('actionType', filters.actionType);
  if (filters.resourceType) params.set('resourceType', filters.resourceType);
  if (filters.resourceId) params.set('resourceId', filters.resourceId);
  if (filters.severity) params.set('severity', filters.severity);
  if (filters.q) params.set('q', filters.q);
  if (filters.createdAfter) params.set('createdAfter', filters.createdAfter);
  if (filters.createdBefore) params.set('createdBefore', filters.createdBefore);
  if (filters.includeAuthDecisions) params.set('includeAuthDecisions', 'true');
  if (filters.platformScope) params.set('platformScope', 'true');
  if (filters.tenantId) params.set('tenantId', filters.tenantId);
}

function buildListQuery(filters: ActivityFilters, pageSize: number, cursor?: string): string {
  const params = new URLSearchParams();
  params.set('pageSize', String(pageSize));
  if (cursor) params.set('cursor', cursor);
  appendFilters(params, filters);
  return params.toString();
}

/**
 * Fetch activity events with cursor-based infinite pagination.
 */
export function useActivityEvents(filters: ActivityFilters = {}, options?: { pageSize?: number }) {
  const pageSize = options?.pageSize ?? DEFAULT_PAGE_SIZE;

  return useInfiniteQuery<
    ApiListResponse<ActivityEvent>,
    ApiError,
    InfiniteData<ApiListResponse<ActivityEvent>>,
    readonly unknown[],
    string | undefined
  >({
    queryKey: [...activityKeys.list(filters), 'infinite', pageSize] as const,
    queryFn: async ({ pageParam }) => {
      const query = buildListQuery(filters, pageSize, pageParam);
      return api.get<ApiListResponse<ActivityEvent>>(`activity?${query}`);
    },
    getNextPageParam: (lastPage) =>
      lastPage.data.pagination.hasMore
        ? (lastPage.data.pagination.nextCursor ?? undefined)
        : undefined,
    initialPageParam: undefined as string | undefined,
    staleTime: 30 * 1000,
  });
}

/**
 * Fetch facet buckets for the filter dropdowns, under the same scope/filters
 * as the list so the options always reflect what the list can show.
 */
export function useActivityFacets(filters: ActivityFilters = {}) {
  return useQuery<ActivityFacets, ApiError>({
    queryKey: activityKeys.facets(filters),
    queryFn: async () => {
      const params = new URLSearchParams();
      appendFilters(params, filters);
      const query = params.toString();
      const response = await api.get<ApiResponse<{ facets: ActivityFacets }>>(
        query ? `activity/facets?${query}` : 'activity/facets'
      );
      return response.data.facets;
    },
    staleTime: 60 * 1000,
  });
}

/** Start an asynchronous export; resolves to the created job's id. */
export function useStartActivityExport() {
  return useMutation<
    { jobId: string },
    ApiError,
    ActivityFilters & { format: ActivityExportFormat }
  >({
    mutationFn: async ({ format, ...filters }) => {
      const response = await api.post<ApiResponse<{ jobId: string; status: string }>>(
        'activity/export',
        {
          format,
          // The export body is a strict Pydantic model keyed `detailType`
          // (the list route's query param is the historical `eventType`).
          detailType: filters.eventType,
          source: filters.source,
          actorId: filters.actorId,
          actorType: filters.actorType,
          actionType: filters.actionType,
          resourceType: filters.resourceType,
          resourceId: filters.resourceId,
          severity: filters.severity || undefined,
          q: filters.q,
          createdAfter: filters.createdAfter,
          createdBefore: filters.createdBefore,
          includeAuthDecisions: filters.includeAuthDecisions,
          platformScope: filters.platformScope,
          tenantId: filters.tenantId,
        }
      );
      return { jobId: response.data.jobId };
    },
  });
}

/**
 * Poll one export job until it settles. The download URL is minted fresh by
 * the server on every read, so refetching after completion is harmless.
 */
export function useActivityExportJob(jobId: string | null) {
  return useQuery<ActivityExportJob, ApiError>({
    queryKey: activityKeys.exportJob(jobId ?? ''),
    enabled: Boolean(jobId),
    queryFn: async () => {
      const response = await api.get<ApiResponse<ActivityExportJob>>(`activity/export/${jobId}`);
      return response.data;
    },
    refetchInterval: (query) => {
      const status = query.state.data?.status;
      return status === 'pending' || status === 'running' ? 2000 : false;
    },
  });
}
