/**
 * useTenantSwitch Hook
 *
 * Orchestrates a full tenant switch: drain work bound to the current tenant,
 * POST to backend, force-refresh the Cognito JWT so the new `custom:tenant_id`
 * claim is picked up, synchronously clear every React Query cache, then
 * invalidate so only observers for the refreshed tenant can refetch.
 *
 * This fixes the bug where `useSwitchTenant` in configHooks.ts never
 * forced a token refresh, leaving the backend on the old tenant for up
 * to 1 hour.
 */

import { useMutation, useQueryClient } from '@tanstack/react-query';
import { useAuth } from '@/features/auth/context/AuthContext';
import { api } from '@/shared/api';
import type { ApiResponse } from '@/shared/api';
import type { ActiveTenant } from '../types/config.types';
import { logger } from '@/utils/logger';
import { drainInFlightWork } from '@/shared/utils/inFlightWork';

interface UseTenantSwitchResult {
  /** Trigger the tenant switch */
  switchTenant: (tenantId: string) => Promise<ActiveTenant>;
  /** Whether the mutation is currently running */
  isPending: boolean;
  /** Whether the mutation ended in an error */
  isError: boolean;
  /** The error object if isError is true */
  error: Error | null;
}

/**
 * Hook that performs a complete tenant switch:
 * 0. Wait (bounded) for in-flight tenant-bound work such as uploads
 * 1. PUT /me/active-tenant to update the active tenant on the backend
 * 2. Force-refresh the Cognito JWT to get updated claims
 * 3. Clear cached tenant data, then invalidate active queries for the new tenant
 */
export function useTenantSwitch(): UseTenantSwitchResult {
  const queryClient = useQueryClient();
  const { forceTokenRefreshAndUpdate } = useAuth();

  const mutation = useMutation({
    mutationFn: async (tenantId: string): Promise<ActiveTenant> => {
      // Step 0: let work that is tied to the CURRENT tenant finish first.
      // Upload sessions are tenant-partitioned, so once the JWT below carries a
      // new tenant, an in-flight upload can no longer be completed -- its object
      // would sit in S3 with no asset and no pipeline run. Bounded so a stuck
      // upload can never trap the user in a workspace; we proceed either way and
      // only warn when it did not settle.
      const drained = await drainInFlightWork();
      if (!drained) {
        logger.warn('[useTenantSwitch] Proceeding with work still in flight', { tenantId });
      }

      // Step 1: Tell the backend to switch the active tenant
      logger.info('[useTenantSwitch] Switching active tenant', { tenantId });
      const response = await api.put<ApiResponse<ActiveTenant>>('me/active-tenant', { tenantId });

      // Step 2: Force Cognito to issue a new JWT with updated tenant claim
      logger.info('[useTenantSwitch] Refreshing auth session');
      await forceTokenRefreshAndUpdate();

      // Step 3: Evict old-tenant data synchronously before any observer can
      // refetch under the refreshed token. Invalidation then applies only to
      // observers recreated for the new tenant.
      logger.info('[useTenantSwitch] Clearing and invalidating query caches');
      queryClient.clear();
      await queryClient.invalidateQueries();

      logger.info('[useTenantSwitch] Tenant switch complete', { tenantId });
      return response.data;
    },
  });

  return {
    switchTenant: mutation.mutateAsync,
    isPending: mutation.isPending,
    isError: mutation.isError,
    error: mutation.error,
  };
}
