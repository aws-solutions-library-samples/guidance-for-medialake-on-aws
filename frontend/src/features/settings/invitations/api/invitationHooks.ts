import type { MemberRole } from '@/shared/types/memberRole';
/**
 * Invitation hooks.
 *
 * Thin React Query wrappers over the tenant invitation API:
 *   - useInvitations(tenantId)      GET  /tenants/{id}/invitations
 *   - useCreateInvitation(tenantId) POST /tenants/{id}/invitations
 *   - useResendInvitation(tenantId) POST /tenants/{id}/invitations/{email}/resend
 *   - useRevokeInvitation(tenantId) DEL  /tenants/{id}/invitations/{email}
 *   - useAcceptInvitation()         POST /invitations/accept
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useAuth } from '@/features/auth/context/AuthContext';
import { api } from '@/shared/api';
import type { ApiItemsResponse, ApiResponse } from '@/shared/api';

export type InvitationStatus = 'pending' | 'accepted' | 'expired' | 'revoked';

export interface Invitation {
  tenantId: string;
  email: string;
  role: MemberRole;
  status: InvitationStatus;
  invitedBy?: string | null;
  createdAt?: string | null;
  expiresAt?: string | null;
  acceptedAt?: string | null;
}

export interface CreateInvitationInput {
  email: string;
  role: MemberRole;
}

const invitationKeys = {
  all: (tenantId: string) => ['invitations', tenantId] as const,
};

export function useInvitations(tenantId: string) {
  return useQuery({
    queryKey: invitationKeys.all(tenantId),
    queryFn: async () => {
      const response = await api.get<ApiItemsResponse<Invitation>>(
        `tenants/${tenantId}/invitations`
      );
      return response.data.items;
    },
    enabled: Boolean(tenantId),
  });
}

export function useCreateInvitation(tenantId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (input: CreateInvitationInput) => {
      const response = await api.post<ApiResponse<Invitation>>(
        `tenants/${tenantId}/invitations`,
        input
      );
      return response.data;
    },
    onSuccess: () => queryClient.invalidateQueries({ queryKey: invitationKeys.all(tenantId) }),
  });
}

export function useResendInvitation(tenantId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (email: string) => {
      const response = await api.post<ApiResponse<Invitation>>(
        `tenants/${tenantId}/invitations/${encodeURIComponent(email)}/resend`,
        {}
      );
      return response.data;
    },
    onSuccess: () => queryClient.invalidateQueries({ queryKey: invitationKeys.all(tenantId) }),
  });
}

export function useRevokeInvitation(tenantId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (email: string) => {
      await api.delete(`tenants/${tenantId}/invitations/${encodeURIComponent(email)}`);
    },
    onSuccess: () => queryClient.invalidateQueries({ queryKey: invitationKeys.all(tenantId) }),
  });
}

export interface AcceptInvitationResult {
  tenantId: string;
  role: string;
  status: string;
}

export function useAcceptInvitation() {
  const queryClient = useQueryClient();
  const { forceTokenRefreshAndUpdate } = useAuth();
  return useMutation({
    mutationFn: async (token: string) => {
      const response = await api.post<ApiResponse<AcceptInvitationResult>>('invitations/accept', {
        token,
      });
      // Accepting creates the membership (and, for a first-time invitee, the
      // active-tenant pointer), but the current JWT was minted before either
      // existed — it has no custom:tenant_id, so every tenant API call would
      // still be rejected. Re-mint it so the new tenant claim is picked up,
      // then refetch everything under that tenant (same as useTenantSwitch).
      await forceTokenRefreshAndUpdate();
      await queryClient.invalidateQueries();
      return response.data;
    },
  });
}
