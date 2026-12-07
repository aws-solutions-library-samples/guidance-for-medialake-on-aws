/**
 * Audit event hooks (Audit Log viewer).
 *
 * Thin React Query wrapper over the audit API:
 *   - useAuditEvents(filters)  GET /audit  (cursor pagination via useInfiniteQuery)
 *
 * The endpoint returns the standard paginated envelope
 * `{ data: { items, pagination: { nextCursor, hasMore, pageSize } } }`. Filters
 * (eventType, actor, severity, createdAfter/createdBefore) are passed through as
 * query params; platform admins holding `platform.audit` may set
 * `platformScope=true` for a cross-tenant view or narrow to one `tenantId`.
 */

import { useInfiniteQuery, type InfiniteData } from '@tanstack/react-query';
import { api } from '@/shared/api';
import type { ApiError, ApiListResponse } from '@/shared/api';

/** Severity levels emitted by the audit pipeline. */
export type AuditSeverity = 'info' | 'warning' | 'critical';

/** A single audit event as returned by `GET /audit`. */
export interface AuditEvent {
  eventId: string;
  tenantId: string;
  /** Emitting domain, e.g. "media-lake.tenants". */
  source: string;
  /** Event name, e.g. "TenantUpdated". */
  detailType: string;
  /** Arbitrary structured payload for the event. */
  detail: Record<string, unknown>;
  timestamp: string;
  performedBy?: string | null;
  severity?: AuditSeverity | null;
}

/** Filter/query inputs for the audit list. All optional. */
export interface AuditEventFilters {
  eventType?: string;
  actor?: string;
  severity?: AuditSeverity | '';
  createdAfter?: string;
  createdBefore?: string;
  /** Platform admins only: request a cross-tenant view. */
  platformScope?: boolean;
  /** Platform admins only: narrow the cross-tenant view to one tenant. */
  tenantId?: string;
}

/** Default page size for the audit list (server clamps to 1-100). */
const DEFAULT_PAGE_SIZE = 25;

export const auditKeys = {
  all: ['audit'] as const,
  list: (filters: AuditEventFilters) => ['audit', 'list', filters] as const,
};

function buildAuditQuery(filters: AuditEventFilters, pageSize: number, cursor?: string): string {
  const params = new URLSearchParams();
  params.set('pageSize', String(pageSize));
  if (cursor) params.set('cursor', cursor);
  if (filters.eventType) params.set('eventType', filters.eventType);
  if (filters.actor) params.set('actor', filters.actor);
  if (filters.severity) params.set('severity', filters.severity);
  if (filters.createdAfter) params.set('createdAfter', filters.createdAfter);
  if (filters.createdBefore) params.set('createdBefore', filters.createdBefore);
  if (filters.platformScope) params.set('platformScope', 'true');
  if (filters.tenantId) params.set('tenantId', filters.tenantId);
  return params.toString();
}

/**
 * Fetch audit events with cursor-based infinite pagination.
 *
 * @param filters - Optional event-type/actor/severity/date/scope filters.
 * @param options - Optional page size override.
 */
export function useAuditEvents(filters: AuditEventFilters = {}, options?: { pageSize?: number }) {
  const pageSize = options?.pageSize ?? DEFAULT_PAGE_SIZE;

  return useInfiniteQuery<
    ApiListResponse<AuditEvent>,
    ApiError,
    InfiniteData<ApiListResponse<AuditEvent>>,
    readonly unknown[],
    string | undefined
  >({
    queryKey: [...auditKeys.list(filters), 'infinite', pageSize] as const,
    queryFn: async ({ pageParam }) => {
      const query = buildAuditQuery(filters, pageSize, pageParam);
      return api.get<ApiListResponse<AuditEvent>>(`audit?${query}`);
    },
    getNextPageParam: (lastPage) =>
      lastPage.data.pagination.hasMore
        ? (lastPage.data.pagination.nextCursor ?? undefined)
        : undefined,
    initialPageParam: undefined as string | undefined,
    staleTime: 30 * 1000,
  });
}
