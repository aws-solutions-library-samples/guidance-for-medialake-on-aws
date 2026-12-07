/**
 * useTenantSummary / useTenantSummaries Hooks
 *
 * React Query hooks for fetching tenant summary data from
 * `GET tenants/{tenantId}/summary`.
 *
 * Used by the Platform Admin Dashboard to show aggregate metrics
 * per tenant (user count, team count, status).
 */

import { useQuery, useQueries } from '@tanstack/react-query';
import { api } from '@/shared/api';
import type { ApiResponse } from '@/shared/api';
import { tenantKeys } from '../api/tenantHooks';
import type { TenantSummary } from '../types/summary';

/**
 * Fetch a single tenant's summary (user count, team count, status).
 *
 * @param tenantId - The tenant to fetch the summary for
 */
export function useTenantSummary(tenantId: string) {
  return useQuery({
    queryKey: tenantKeys.custom('summary', tenantId),
    queryFn: async (): Promise<TenantSummary> => {
      const response = await api.get<ApiResponse<TenantSummary>>(`tenants/${tenantId}/summary`);
      return response.data;
    },
    enabled: !!tenantId,
    staleTime: 2 * 60 * 1000,
  });
}

/**
 * Fetch summaries for multiple tenants in parallel.
 *
 * Maps over a list of tenant IDs, issuing one `GET tenants/{id}/summary`
 * request per tenant. Results are returned as an array of query results
 * matching the input order.
 *
 * @param tenantIds - Array of tenant IDs to fetch summaries for
 */
export function useTenantSummaries(tenantIds: string[]) {
  return useQueries({
    queries: tenantIds.map((tenantId) => ({
      queryKey: tenantKeys.custom('summary', tenantId),
      queryFn: async (): Promise<TenantSummary> => {
        const response = await api.get<ApiResponse<TenantSummary>>(`tenants/${tenantId}/summary`);
        return response.data;
      },
      enabled: !!tenantId,
      staleTime: 2 * 60 * 1000,
    })),
  });
}
