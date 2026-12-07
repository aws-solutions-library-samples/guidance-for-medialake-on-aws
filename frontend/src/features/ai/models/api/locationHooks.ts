/**
 * Runtime-model locations: the list, the attach to a
 * `PLATFORM` satellite, enable and disable, an on-demand probe, and decommission. Every mutation
 * sends an Idempotency-Key, which the runtime API requires.
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { api, createQueryKeys, type ApiResponse } from '@/shared/api';
import type { PlatformSatellite, RuntimeLocation, RuntimeLocationHealth } from '../types';

export const locationKeys = createQueryKeys<Record<string, never>>('runtime-locations');

const key = () => ({ headers: { 'Idempotency-Key': crypto.randomUUID() } });

/** Provisioning and decommission move through several states over minutes. */
const MOVING = new Set(['registering', 'probing', 'decommissioning', 'cleanup_pending']);

export function useRuntimeLocations() {
  return useQuery({
    queryKey: locationKeys.custom('list'),
    queryFn: async () =>
      (await api.get<ApiResponse<{ items: RuntimeLocation[] }>>('models/runtime/locations')).data
        ?.items ?? [],
    staleTime: 15 * 1000,
    refetchInterval: (q) =>
      (q.state.data ?? []).some((l) => MOVING.has(l.status)) ? 15000 : false,
  });
}

export function useRuntimeLocationHealth(locationId: string | null) {
  return useQuery({
    queryKey: locationKeys.custom('health', locationId ?? ''),
    enabled: Boolean(locationId),
    queryFn: async () =>
      (
        await api.get<ApiResponse<RuntimeLocationHealth>>(
          `models/runtime/locations/${locationId}/health`
        )
      ).data,
  });
}

/** `PLATFORM` satellites, for the attach dialog. */
export function usePlatformSatellites(enabled: boolean) {
  return useQuery({
    queryKey: locationKeys.custom('platform-satellites'),
    enabled,
    queryFn: async () =>
      (
        await api.get<ApiResponse<{ items: PlatformSatellite[] }>>(
          'config/settings/regions?owner=platform'
        )
      ).data?.items.filter((s) => s.type !== 'primary' && s.satelliteId) ?? [],
  });
}

function useLocationMutation<T>(run: (input: T) => Promise<unknown>) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: run,
    onSuccess: () => client.invalidateQueries({ queryKey: locationKeys.all }),
  });
}

export interface AttachLocationInput {
  locationId: string;
  satelliteId: string;
  networkProfile: 'managed';
}

export function useAttachLocation() {
  return useLocationMutation((input: AttachLocationInput) =>
    api.post('models/runtime/locations', input, key())
  );
}

export function useSetLocationEnabled() {
  return useLocationMutation((input: { location: RuntimeLocation; enabled: boolean }) =>
    api.patch(
      `models/runtime/locations/${input.location.locationId}`,
      {
        recordVersion: input.location.recordVersion,
        status: input.enabled ? 'enabled' : 'disabled',
      },
      key()
    )
  );
}

export function useProbeLocation() {
  return useLocationMutation((locationId: string) =>
    api.post(`models/runtime/locations/${locationId}/probe`, undefined, key())
  );
}

export function useDecommissionLocation() {
  return useLocationMutation((locationId: string) =>
    api.delete(`models/runtime/locations/${locationId}`, undefined, key())
  );
}
