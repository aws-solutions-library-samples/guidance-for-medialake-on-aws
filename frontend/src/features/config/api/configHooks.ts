/**
 * Configuration Service API Hooks
 *
 * React Query hooks for collection types and system settings.
 *
 * NOTE: Tenant CRUD and member management hooks have moved to
 * `@/features/tenants/api/tenantHooks.ts` as part of the Tenants
 * standalone service migration. The hooks below at `/me/*` paths
 * remain here because they belong to the Me Service, not the
 * Tenants Service.
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { api, createQueryKeys, meKeys } from '@/shared/api';
import type { ApiResponse, ApiItemsResponse } from '@/shared/api';
import type {
  SystemSettings,
  UpdateSystemSettingsInput,
  TenantMembership,
  ActiveTenant,
  TenantPolicy,
  UpdateTenantPolicyInput,
} from '../types/config.types';

// Query keys
export const configKeys = createQueryKeys('config');

// Tenant policy (library flags, cost confirmation) — readable by every user of the tenant.

export function useTenantPolicy(options?: { enabled?: boolean }) {
  return useQuery({
    queryKey: configKeys.custom('policy'),
    queryFn: async () => {
      const response = await api.get<ApiResponse<TenantPolicy>>('config/policy');
      return response.data;
    },
    staleTime: 10 * 60 * 1000,
    enabled: options?.enabled ?? true,
  });
}

/** `PUT config/policy` (tenant admins): a partial merge, answering the effective policy. */
export function useUpdateTenantPolicy() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (input: UpdateTenantPolicyInput) => {
      const response = await api.put<ApiResponse<TenantPolicy>>('config/policy', input);
      return response.data;
    },
    onSuccess: (policy) => {
      queryClient.setQueryData(configKeys.custom('policy'), policy);
    },
  });
}

// System Settings Hooks

export function useSystemSettings() {
  return useQuery({
    queryKey: configKeys.custom('system'),
    queryFn: async () => {
      const response = await api.get<ApiResponse<SystemSettings>>('config/system');
      return response.data;
    },
    staleTime: 10 * 60 * 1000,
  });
}

/**
 * Update platform system settings ("tenant defaults") via PATCH /config/system.
 * Requires `config:update` (platform-plane). Merges the returned authoritative
 * settings back into the cache so the toggles reflect server state immediately.
 */
export function useUpdateSystemSettings() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (input: UpdateSystemSettingsInput) => {
      const response = await api.patch<ApiResponse<SystemSettings>>('config/system', input);
      return response.data;
    },
    onSuccess: (updated) => {
      queryClient.setQueryData(configKeys.custom('system'), updated);
    },
  });
}

// Me Tenant Hooks (multi-org membership — /me/* paths)

export function useMyTenants() {
  return useQuery({
    queryKey: meKeys.custom('tenants'),
    queryFn: async () => {
      const response = await api.get<ApiItemsResponse<TenantMembership>>('me/tenants');
      return response.data.items;
    },
    staleTime: 2 * 60 * 1000,
  });
}

export function useActiveTenant() {
  return useQuery({
    queryKey: meKeys.custom('active-tenant'),
    queryFn: async () => {
      const response = await api.get<ApiResponse<ActiveTenant>>('me/active-tenant');
      return response.data;
    },
    staleTime: 2 * 60 * 1000,
  });
}

export function useSwitchTenant() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (tenantId: string) => {
      const response = await api.put<ApiResponse<ActiveTenant>>('me/active-tenant', { tenantId });
      return response.data;
    },
    onSuccess: () => {
      // Invalidate everything — tenant context changed
      queryClient.invalidateQueries({ queryKey: meKeys.custom('active-tenant') });
      queryClient.invalidateQueries({ queryKey: meKeys.custom('tenants') });
      queryClient.invalidateQueries();
    },
  });
}
