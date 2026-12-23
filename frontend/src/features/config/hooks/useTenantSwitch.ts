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
import { getAuthSession, subscribeToAuthSession } from '@/features/auth/store/authStore';
import { api } from '@/shared/api';
import type { ApiResponse } from '@/shared/api';
import type { ActiveTenant } from '../types/config.types';
import { logger } from '@/utils/logger';
import {
  beginTenantChange,
  drainInFlightWork,
  noteSessionTenant,
} from '@/shared/utils/inFlightWork';
import { getChatState } from '@/features/chat/store/chatStore';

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
 * 3. Clear cached tenant data and the active chat session, then invalidate active queries
 *    for the new tenant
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

      // Step 3: Evict old-tenant data and refetch what is on screen under the refreshed token.
      // `resetQueries` cancels fetches still running under the old token, empties every query
      // and refetches the active ones. `clear()` removed the queries instead: the token refresh
      // re-keys the frame, whose new readers had already fetched under the old token, and a
      // reader left on a removed query kept that answer (the old tenant's name) with nothing
      // to refetch it.
      logger.info('[useTenantSwitch] Resetting query caches');
      const reset = queryClient.resetQueries();
      // The active chat session belongs to the old tenant.
      getChatState().actions.clearActiveSession();
      await reset;

      logger.info('[useTenantSwitch] Tenant switch complete', { tenantId });
      return response.data;
    },
    // A tenant change, from before the drain to the end of the switch. Work that must never be
    // sent under the next tenant's token (the Agents tab layout) holds back while it runs. It
    // counts as a change when the session store first carries the new tenant, inside the token
    // refresh: the same update that remounts the tenant-keyed frame. A refresh that throws
    // stores no tokens, so nothing counts and that work may go on. Each call keeps its own mark
    // in the mutation's context, so overlapping calls each end their own.
    onMutate: () => {
      const end = beginTenantChange(getAuthSession().user?.tenantId);
      const unsubscribe = subscribeToAuthSession((session) =>
        noteSessionTenant(session.user?.tenantId)
      );
      return { end, unsubscribe };
    },
    onSettled: (_data, _error, _tenantId, context) => {
      context?.unsubscribe();
      context?.end();
    },
  });

  return {
    switchTenant: mutation.mutateAsync,
    isPending: mutation.isPending,
    isError: mutation.isError,
    error: mutation.error,
  };
}
