/**
 * Regions API Hooks
 *
 * CRUD hooks via createResourceHooks factory + custom health and sync hooks.
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { api, createQueryKeys, createResourceHooks } from '@/shared/api';
import { logger } from '@/utils/logger';
import type {
  AggregateHealth,
  CreateSatelliteInput,
  RegionFilters,
  SatelliteHealth,
  SatelliteRecord,
  UpdateSatelliteInput,
} from '../types';
import { useRegionOwner, withOwner, type RegionOwner } from './owner';

export { RegionOwnerContext, useRegionOwner, withOwner, type RegionOwner } from './owner';

// Query Keys

export const regionKeys = createQueryKeys<RegionFilters>('settings-regions');

export const regionHealthKeys = {
  all: ['settings-regions', 'health'] as const,
  satellite: (id: string) => [...regionHealthKeys.all, id] as const,
  aggregate: () => [...regionHealthKeys.all, 'aggregate'] as const,
};

// CRUD Hooks (via factory)

const hooks = createResourceHooks<
  SatelliteRecord,
  CreateSatelliteInput,
  UpdateSatelliteInput,
  RegionFilters
>({
  name: 'Region',
  basePath: 'config/settings/regions',
  keys: regionKeys,
  staleTime: 30 * 1000,
});

/** The page owner's regions: the tenant's, or `PLATFORM`'s (a separate cache entry). */
export function useRegions() {
  const owner = useRegionOwner();
  return hooks.useList(owner === 'platform' ? { owner: 'platform' } : undefined);
}
export const useRegion = hooks.useDetail;
export const useUpdateRegion = hooks.useUpdate;

/** Enable a same-account region for the page's owner. */
export function useCreateRegion() {
  const owner = useRegionOwner();
  const queryClient = useQueryClient();
  return useMutation<SatelliteRecord, Error, CreateSatelliteInput>({
    mutationFn: async (input) =>
      (
        await api.post<{ data: SatelliteRecord }>(
          withOwner('config/settings/regions', owner),
          input
        )
      ).data,
    onSuccess: () => void queryClient.invalidateQueries({ queryKey: regionKeys.all }),
    onError: (error) => logger.error('[Regions] Enable failed', { owner, error }),
  });
}

const ownerOf = (owner: RegionOwner) => owner;

/**
 * Delete (decommission) a satellite region with force=true to skip grace period.
 */
export function useDeleteRegion() {
  const owner = useRegionOwner();
  const queryClient = useQueryClient();

  return useMutation<void, Error, string>({
    mutationFn: async (satelliteId: string) => {
      await api.delete(withOwner(`config/settings/regions/${satelliteId}?force=true`, owner));
    },
    onSuccess: (_data, satelliteId) => {
      logger.info('[Regions] Region decommissioned', { satelliteId });
      void queryClient.invalidateQueries({ queryKey: regionKeys.all });
    },
    onError: (error, satelliteId) => {
      logger.error('[Regions] Decommission failed', { satelliteId, error });
    },
  });
}

// Health Hooks

/**
 * Fetch health status for a single satellite region.
 */
export function useRegionHealth(satelliteId: string | null | undefined) {
  const owner = useRegionOwner();
  return useQuery<SatelliteHealth>({
    queryKey: [...regionHealthKeys.satellite(satelliteId ?? ''), ownerOf(owner)],
    queryFn: async () => {
      const response = await api.get<{ data: SatelliteHealth }>(
        withOwner(`config/settings/regions/${satelliteId}/health`, owner)
      );
      return response.data;
    },
    enabled: !!satelliteId,
    staleTime: 30 * 1000,
  });
}

/**
 * Fetch aggregate health summary across all active satellites.
 */
export function useAggregateHealth() {
  const owner = useRegionOwner();
  return useQuery<AggregateHealth>({
    queryKey: [...regionHealthKeys.aggregate(), ownerOf(owner)],
    queryFn: async () => {
      const response = await api.get<{ data: AggregateHealth }>(
        withOwner('config/settings/regions/health', owner)
      );
      return response.data;
    },
    staleTime: 30 * 1000,
  });
}

// Cross-Account Hooks

/**
 * Generate a CloudFormation template for cross-account onboarding.
 */
export function useGenerateTemplate() {
  const owner = useRegionOwner();
  return useMutation<
    {
      registrationId: string;
      template: string;
      templateUrl: string;
      consoleUrl: string;
      externalId: string;
      mediaLakePrincipal: string;
      trustPolicy: string;
      expiresAt: string;
      stackVersion: string;
    },
    Error,
    { targetAccountId: string; regions: string[]; displayName?: string }
  >({
    mutationFn: async (input) => {
      const response = await api.post<{
        data: {
          registrationId: string;
          template: string;
          templateUrl: string;
          consoleUrl: string;
          externalId: string;
          mediaLakePrincipal: string;
          trustPolicy: string;
          expiresAt: string;
          stackVersion: string;
        };
      }>(withOwner('config/settings/regions/generate-template', owner), input);
      return response.data;
    },
    onError: (error) => {
      logger.error('[Regions] Generate template failed', { error });
    },
  });
}

/**
 * Validate cross-account trust by attempting AssumeRole.
 */
export function useValidateTrust() {
  const owner = useRegionOwner();
  const queryClient = useQueryClient();

  return useMutation<
    { status: string; satelliteIds: string[] },
    Error,
    { trustRoleArn: string; executionRoleArn: string; registrationId?: string }
  >({
    mutationFn: async (input) => {
      const response = await api.post<{
        data: { status: string; satelliteIds: string[] };
      }>(withOwner('config/settings/regions/validate-trust', owner), input);
      return response.data;
    },
    onSuccess: () => {
      logger.info('[Regions] Trust validated');
      void queryClient.invalidateQueries({ queryKey: regionKeys.all });
    },
    onError: (error) => {
      logger.error('[Regions] Trust validation failed', { error });
    },
  });
}

/**
 * Fetch the cross-account registration for a target account ID.
 */
export function useRegistration(accountId: string | null | undefined) {
  const owner = useRegionOwner();
  return useQuery<{
    registrationId: string;
    targetAccountId: string;
    regions: string[];
    enabledServices: string[];
    externalId: string;
    status: string;
    displayName: string;
  }>({
    queryKey: regionKeys.custom('registration', accountId ?? '', owner),
    queryFn: async () => {
      const response = await api.get<{
        data: {
          registrationId: string;
          targetAccountId: string;
          regions: string[];
          enabledServices: string[];
          externalId: string;
          status: string;
          displayName: string;
        };
      }>(withOwner(`config/settings/regions/registrations/${accountId}`, owner));
      return response.data;
    },
    enabled: !!accountId,
    staleTime: 60 * 1000,
  });
}

/**
 * Regenerate a CF template with updated regions for an existing registration.
 */
export function useUpdateRegionsTemplate() {
  const owner = useRegionOwner();
  const queryClient = useQueryClient();

  return useMutation<
    {
      template: string;
      templateUrl: string;
      consoleUrl: string;
      externalId: string;
      expiresAt: string;
      stackVersion: string;
      regions: string[];
    },
    Error,
    { registrationId: string; regions: string[]; enabledServices?: string[] }
  >({
    mutationFn: async (input) => {
      const response = await api.post<{
        data: {
          template: string;
          templateUrl: string;
          consoleUrl: string;
          externalId: string;
          expiresAt: string;
          stackVersion: string;
          regions: string[];
        };
      }>(withOwner('config/settings/regions/update-template', owner), input);
      return response.data;
    },
    onSuccess: () => {
      logger.info('[Regions] Template updated with new regions');
      void queryClient.invalidateQueries({ queryKey: regionKeys.all });
    },
    onError: (error) => {
      logger.error('[Regions] Update template failed', { error });
    },
  });
}

// Sync Hook

/**
 * Trigger layer + artifact sync for a satellite region.
 */
export function useSyncRegion() {
  const owner = useRegionOwner();
  const queryClient = useQueryClient();

  return useMutation<void, Error, string>({
    mutationFn: async (satelliteId: string) => {
      await api.post(withOwner(`config/settings/regions/${satelliteId}/sync`, owner));
    },
    onSuccess: (_data, satelliteId) => {
      logger.info('[Regions] Sync triggered', { satelliteId });
      void queryClient.invalidateQueries({ queryKey: regionKeys.all });
      void queryClient.invalidateQueries({
        queryKey: regionHealthKeys.satellite(satelliteId),
      });
    },
    onError: (error, satelliteId) => {
      logger.error('[Regions] Sync failed', { satelliteId, error });
    },
  });
}
