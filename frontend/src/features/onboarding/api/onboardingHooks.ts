/**
 * Onboarding API hooks.
 *
 * Per-user product-tour state is read/written through the me/settings
 * `onboarding` namespace (see features/me). This module covers the
 * platform-level system-setup state served by the config service:
 *
 *   GET   /config/onboarding          read state (any authenticated user)
 *   PATCH /config/onboarding          update status/steps/version/enabled (admin)
 *   POST  /config/onboarding/reset    reset to pending (admin)
 */

import { useQuery, useMutation, useQueryClient, type UseQueryOptions } from '@tanstack/react-query';
import { api, ApiError } from '@/shared/api';
import type { ApiResponse } from '@/shared/api/types';
import { logger } from '@/utils/logger';
import type {
  SystemOnboardingState,
  TenantOnboardingPolicy,
  UpdateSystemOnboardingRequest,
} from '../types/onboarding.types';

const SYSTEM_ONBOARDING_PATH = 'config/onboarding';

export const onboardingKeys = {
  all: ['onboarding'] as const,
  system: () => [...onboardingKeys.all, 'system'] as const,
  tenantPolicy: () => [...onboardingKeys.all, 'tenant-policy'] as const,
};

const TENANT_POLICY_PATH = 'config/onboarding/tenant';

/**
 * Read the platform system-setup onboarding state. Readable by any
 * authenticated user; the client uses `enabled` + `status` to decide whether to
 * surface the admin walkthrough and to honor the org-wide kill switch.
 */
export function useSystemOnboarding(
  options?: Omit<UseQueryOptions<SystemOnboardingState, ApiError>, 'queryKey' | 'queryFn'>
) {
  return useQuery<SystemOnboardingState, ApiError>({
    queryKey: onboardingKeys.system(),
    queryFn: async () => {
      const response = await api.get<ApiResponse<SystemOnboardingState>>(SYSTEM_ONBOARDING_PATH);
      return response.data;
    },
    staleTime: 5 * 60 * 1000,
    ...options,
  });
}

/** Update the platform system-setup onboarding state (platform admin only). */
export function useUpdateSystemOnboarding() {
  const queryClient = useQueryClient();

  return useMutation<SystemOnboardingState, ApiError, UpdateSystemOnboardingRequest>({
    mutationFn: async (data) => {
      const response = await api.patch<ApiResponse<SystemOnboardingState>>(
        SYSTEM_ONBOARDING_PATH,
        data
      );
      return response.data;
    },
    onSuccess: (updated) => {
      queryClient.setQueryData(onboardingKeys.system(), updated);
      logger.info('[Onboarding] System onboarding updated', { status: updated.status });
    },
    onError: (error) => {
      logger.error('[Onboarding] System onboarding update failed', {
        code: error.code,
        message: error.message,
      });
    },
  });
}

/**
 * This tenant's onboarding policy. Readable by every user; the app shell reads it
 * on load to decide whether to greet them or offer tours.
 */
export function useTenantOnboardingPolicy() {
  return useQuery<TenantOnboardingPolicy, ApiError>({
    queryKey: onboardingKeys.tenantPolicy(),
    queryFn: async () => {
      const response = await api.get<ApiResponse<TenantOnboardingPolicy>>(TENANT_POLICY_PATH);
      return response.data;
    },
    staleTime: 5 * 60 * 1000,
  });
}

/** Set this tenant's onboarding policy (tenant administrators). */
export function useUpdateTenantOnboardingPolicy() {
  const queryClient = useQueryClient();
  return useMutation<TenantOnboardingPolicy, ApiError, { enabled: boolean }>({
    mutationFn: async (body) => {
      const response = await api.put<ApiResponse<TenantOnboardingPolicy>>(TENANT_POLICY_PATH, body);
      return response.data;
    },
    onSuccess: (updated) => {
      queryClient.setQueryData(onboardingKeys.tenantPolicy(), updated);
      logger.info('[Onboarding] Tenant onboarding policy updated', { enabled: updated.enabled });
    },
    onError: (error) => {
      logger.error('[Onboarding] Tenant onboarding policy update failed', {
        code: error.code,
        message: error.message,
      });
    },
  });
}

/** Reset the platform system-setup onboarding to pending (platform admin only). */
export function useResetSystemOnboarding() {
  const queryClient = useQueryClient();

  return useMutation<SystemOnboardingState, ApiError, void>({
    mutationFn: async () => {
      const response = await api.post<ApiResponse<SystemOnboardingState>>(
        `${SYSTEM_ONBOARDING_PATH}/reset`
      );
      return response.data;
    },
    onSuccess: (reset) => {
      queryClient.setQueryData(onboardingKeys.system(), reset);
      logger.info('[Onboarding] System onboarding reset');
    },
  });
}
