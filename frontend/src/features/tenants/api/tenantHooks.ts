/**
 * Tenant Service API Hooks
 *
 * React Query hooks for the standalone Tenants Service at `/tenants/*`.
 * Migrated from configHooks.ts to align with the V2 domain service architecture.
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import {
  api,
  createQueryKeys,
  createFlexibleActionMutation,
  insertEntityIntoLists,
  patchEntityInLists,
  removeEntityFromLists,
  restoreLists,
  scheduleListReconcile,
  snapshotLists,
} from '@/shared/api';
import type { ApiResponse, ApiItemsResponse, OptimisticContext } from '@/shared/api';
import { useActiveTenant } from '@/features/config/api/configHooks';
import type {
  Tenant,
  TenantFilters,
  CreateTenantInput,
  UpdateTenantInput,
  UpdateTenantLimitsInput,
  UpdateTenantSettingsInput,
  MemberTenantSettings,
  UpdateTenantBrandingInput,
  TenantMember,
  AddMemberInput,
} from '../types';

// Query Keys

export const tenantKeys = createQueryKeys<TenantFilters>('tenants');

// Tenant Query Hooks

/** Fetch all tenants with optional status filter. */
export function useTenants(filters?: TenantFilters) {
  return useQuery({
    queryKey: filters ? tenantKeys.list(filters) : tenantKeys.lists(),
    queryFn: async () => {
      const params = filters?.status ? `?status=${filters.status}` : '';
      const response = await api.get<ApiItemsResponse<Tenant>>(`tenants${params}`);
      return response.data.items;
    },
    staleTime: 5 * 60 * 1000,
  });
}

/**
 * Fetch a single tenant by ID.
 *
 * `GET /tenants/{id}` requires `tenants:read` (platform/tenant-admin), so callers
 * that may run for a non-privileged user MUST pass `enabled: false` when the user
 * can't read tenants — otherwise the query fires and 403s. (An unsuppressed 403
 * previously retried in a storm; see the apiClient status-normalization fix.)
 */
export function useTenant(id: string, options?: { enabled?: boolean }) {
  return useQuery({
    queryKey: tenantKeys.detail(id),
    queryFn: async () => {
      const response = await api.get<ApiResponse<Tenant>>(`tenants/${id}`);
      return response.data;
    },
    enabled: !!id && (options?.enabled ?? true),
    staleTime: 5 * 60 * 1000,
  });
}

// Tenant CRUD Mutation Hooks

/** Create a new tenant. */
export function useCreateTenant() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (input: CreateTenantInput) => {
      const response = await api.post<ApiResponse<Tenant>>('tenants', input);
      return response.data;
    },
    onSuccess: async (created) => {
      // Read-your-writes: insert the authoritative tenant into the list now,
      // then reconcile after the projection SLA instead of invalidating now.
      await queryClient.cancelQueries({ queryKey: tenantKeys.lists() });
      insertEntityIntoLists<Tenant>(queryClient, tenantKeys.lists(), created, {
        keyField: 'tenantId',
      });
      scheduleListReconcile(queryClient, tenantKeys.lists());
    },
  });
}

/** Update a tenant's basic info. */
export function useUpdateTenant(tenantId: string) {
  const queryClient = useQueryClient();
  return useMutation<Tenant, Error, UpdateTenantInput, OptimisticContext<Tenant>>({
    mutationFn: async (input: UpdateTenantInput) => {
      const response = await api.patch<ApiResponse<Tenant>>(`tenants/${tenantId}`, input);
      return response.data;
    },
    onMutate: async (input) => {
      await queryClient.cancelQueries({ queryKey: tenantKeys.lists() });
      const previousLists = snapshotLists(queryClient, tenantKeys.lists());
      patchEntityInLists<Tenant>(
        queryClient,
        tenantKeys.lists(),
        tenantId,
        input as Partial<Tenant>,
        'tenantId'
      );
      return { previousLists };
    },
    onError: (_error, _input, context) => {
      restoreLists(queryClient, context?.previousLists);
    },
    onSuccess: (updated) => {
      // Swap the authoritative server entity into list rows, then reconcile.
      patchEntityInLists<Tenant>(
        queryClient,
        tenantKeys.lists(),
        tenantId,
        () => updated,
        'tenantId'
      );
      void queryClient.invalidateQueries({ queryKey: tenantKeys.detail(tenantId) });
      scheduleListReconcile(queryClient, tenantKeys.lists());
    },
  });
}

/** Delete a tenant. */
export function useDeleteTenant() {
  const queryClient = useQueryClient();
  return useMutation<
    { tenantId: string; status: string },
    Error,
    string,
    OptimisticContext<Tenant>
  >({
    // Deletion requires TRIPLE confirmation on the irreversible cascade:
    // `confirm` + `confirmTenantId` (must equal the path id) + `confirmErasure`.
    // The dialog collects the retyped id + erasure acknowledgement; here we send
    // all three so the backend doesn't reject with DELETE_CONFIRMATION_REQUIRED.
    mutationFn: async (tenantId: string) => {
      const response = await api.delete<ApiResponse<{ tenantId: string; status: string }>>(
        `tenants/${tenantId}`,
        {
          confirm: true,
          confirmTenantId: tenantId,
          confirmErasure: true,
        }
      );
      return response.data;
    },
    onMutate: async (tenantId) => {
      await queryClient.cancelQueries({ queryKey: tenantKeys.lists() });
      const previousLists = snapshotLists(queryClient, tenantKeys.lists());
      removeEntityFromLists<Tenant>(queryClient, tenantKeys.lists(), tenantId, 'tenantId');
      return { previousLists };
    },
    onError: (_error, _tenantId, context) => {
      restoreLists(queryClient, context?.previousLists);
    },
    onSuccess: () => {
      scheduleListReconcile(queryClient, tenantKeys.lists());
    },
  });
}

// Tenant Sub-Resource Mutation Hooks

/** Update a tenant's resource limits. */
export function useUpdateTenantLimits(tenantId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (input: UpdateTenantLimitsInput) => {
      const response = await api.patch<ApiResponse<Tenant>>(`tenants/${tenantId}/limits`, input);
      return response.data;
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: tenantKeys.all });
    },
  });
}

/** Update a tenant's settings. */
export function useUpdateTenantSettings(tenantId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (input: UpdateTenantSettingsInput) => {
      const response = await api.patch<ApiResponse<Tenant>>(`tenants/${tenantId}/settings`, input);
      return response.data;
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: tenantKeys.all });
    },
  });
}

/**
 * The signed-in member's own active-tenant settings (`GET tenants/member-settings`).
 *
 * Any member may read it. The query key carries the active tenant id, so a tenant
 * switch refetches. The screen only uses it to hide things: while it loads or if it
 * fails, `data` is undefined and callers must show the screen as usual (the server
 * is the gate).
 */
export function useMemberTenantSettings() {
  const { data: activeTenant } = useActiveTenant();
  const tenantId = activeTenant?.tenantId;
  return useQuery({
    queryKey: tenantKeys.custom('member-settings', tenantId ?? ''),
    queryFn: async () => {
      const response = await api.get<ApiResponse<MemberTenantSettings>>('tenants/member-settings');
      return response.data;
    },
    enabled: Boolean(tenantId),
    staleTime: 60 * 1000,
  });
}

/** Update a tenant's branding. */
export function useUpdateTenantBranding(tenantId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (input: UpdateTenantBrandingInput) => {
      const response = await api.patch<ApiResponse<Tenant>>(`tenants/${tenantId}/branding`, input);
      return response.data;
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: tenantKeys.all });
    },
  });
}

// Tenant Action Hooks (non-CRUD)

/** Deactivate a tenant. */
export const useDeactivateTenant = createFlexibleActionMutation<Tenant, { tenantId: string }>({
  name: 'DeactivateTenant',
  basePath: 'tenants/{tenantId}',
  action: 'deactivate',
  transformResponse: (response) => (response as ApiResponse<Tenant>).data,
  invalidateKeys: (_queryClient, { tenantId }) => [
    [...tenantKeys.all],
    [...tenantKeys.detail(tenantId)],
  ],
});

/** Suspend a tenant — distinct, more-severe state than deactivate. */
export const useSuspendTenant = createFlexibleActionMutation<Tenant, { tenantId: string }>({
  name: 'SuspendTenant',
  basePath: 'tenants/{tenantId}',
  action: 'suspend',
  transformResponse: (response) => (response as ApiResponse<Tenant>).data,
  invalidateKeys: (_queryClient, { tenantId }) => [
    [...tenantKeys.all],
    [...tenantKeys.detail(tenantId)],
  ],
});

/** Reactivate a tenant (from inactive OR suspended → active). */
export const useReactivateTenant = createFlexibleActionMutation<Tenant, { tenantId: string }>({
  name: 'ReactivateTenant',
  basePath: 'tenants/{tenantId}',
  action: 'reactivate',
  transformResponse: (response) => (response as ApiResponse<Tenant>).data,
  invalidateKeys: (_queryClient, { tenantId }) => [
    [...tenantKeys.all],
    [...tenantKeys.detail(tenantId)],
  ],
});

// Tenant Member Hooks

/** Fetch members of a tenant. */
export function useTenantMembers(tenantId: string) {
  return useQuery({
    queryKey: tenantKeys.custom('members', tenantId),
    queryFn: async () => {
      const response = await api.get<ApiResponse<{ items: TenantMember[] }>>(
        `tenants/${tenantId}/members`
      );
      return response.data?.items ?? [];
    },
    enabled: !!tenantId,
    staleTime: 2 * 60 * 1000,
  });
}

/** Add a member to a tenant. */
export function useAddTenantMember(tenantId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (input: AddMemberInput) => {
      const response = await api.post<ApiResponse<TenantMember>>(
        `tenants/${tenantId}/members`,
        input
      );
      return response.data;
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: tenantKeys.custom('members', tenantId) });
    },
  });
}

/** Remove a member from a tenant. */
export function useRemoveTenantMember(tenantId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (userId: string) => {
      await api.delete(`tenants/${tenantId}/members/${userId}`);
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: tenantKeys.custom('members', tenantId) });
    },
  });
}

/** Update a tenant member's role. */
export function useUpdateTenantMemberRole(tenantId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async ({ userId, role }: { userId: string; role: string }) => {
      const response = await api.patch<ApiResponse<TenantMember>>(
        `tenants/${tenantId}/members/${userId}/role`,
        { role }
      );
      return response.data;
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: tenantKeys.custom('members', tenantId) });
    },
  });
}
