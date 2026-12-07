/**
 * Delegation Console API hooks.
 *
 * React Query hooks over the tenants service delegation routes:
 *   GET  /tenants/:tenantId/delegation             — effective postures
 *   PUT  /tenants/:tenantId/delegation/:capability — set a capability's posture
 *
 * Consumes the delegation backend (model + enforcement); this is the platform-admin
 * management surface. All calls use the shared `api` client (no raw fetch, no
 * leading slash).
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { api } from '@/shared/api';
import type { ApiItemsResponse, ApiResponse } from '@/shared/api';

export type DelegationPosture = 'delegated' | 'reserved' | 'forced';

export interface DelegationControl {
  capability: string;
  posture: DelegationPosture;
  forcedValue: boolean | null;
  source: 'override' | 'default';
}

export interface SetDelegationInput {
  tenantId: string;
  capability: string;
  posture: DelegationPosture;
  forcedValue?: boolean | null;
}

export const delegationKeys = {
  all: ['delegation'] as const,
  tenant: (tenantId: string) => [...delegationKeys.all, tenantId] as const,
};

/** Fetch a tenant's effective per-capability delegation postures. */
export function useDelegation(tenantId: string) {
  return useQuery({
    queryKey: delegationKeys.tenant(tenantId),
    queryFn: async () => {
      const response = await api.get<ApiItemsResponse<DelegationControl>>(
        `tenants/${tenantId}/delegation`
      );
      return response.data.items;
    },
    enabled: Boolean(tenantId),
    staleTime: 60 * 1000,
  });
}

/** Set a capability's delegation posture (platform admin). */
export function useSetDelegation(tenantId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (input: SetDelegationInput) => {
      const body: Record<string, unknown> = { posture: input.posture };
      if (input.forcedValue !== undefined && input.forcedValue !== null) {
        body.forcedValue = input.forcedValue;
      }
      const response = await api.put<ApiResponse<DelegationControl>>(
        `tenants/${input.tenantId}/delegation/${input.capability}`,
        body
      );
      return response.data;
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: delegationKeys.tenant(tenantId) });
    },
  });
}
