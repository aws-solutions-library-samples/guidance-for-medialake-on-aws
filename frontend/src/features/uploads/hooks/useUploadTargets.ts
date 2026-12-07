/**
 * Upload destination hooks — grant-filtered targets + location memory.
 *
 * Targets come from GET /uploads/targets (server-side union of the caller's
 * user+team grants — what is listed is exactly what is uploadable, so no
 * client-side permission logic exists here). Locations are the caller's
 * recents (top 3, auto-recorded on targeted presigns) + favorites.
 */

import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import {
  addFavoriteLocation,
  getUploadAccess,
  listUploadAliases,
  listUploadLocations,
  listUploadTargets,
  removeFavoriteLocation,
  setUploadAccess,
} from '../api';
import type { UploadAccessMode, UploadLocation, UploadTarget } from '../config/types';

const TARGETS_KEY = ['uploads', 'targets'] as const;
const LOCATIONS_KEY = ['uploads', 'locations'] as const;

export function useUploadTargets() {
  return useQuery({
    queryKey: TARGETS_KEY,
    queryFn: listUploadTargets,
    staleTime: 60_000,
  });
}

export function useUploadLocations() {
  return useQuery({
    queryKey: LOCATIONS_KEY,
    queryFn: listUploadLocations,
    staleTime: 30_000,
  });
}

export function useFavoriteLocation() {
  const queryClient = useQueryClient();
  const invalidate = () => queryClient.invalidateQueries({ queryKey: LOCATIONS_KEY });
  const add = useMutation({
    mutationFn: (location: UploadLocation) => addFavoriteLocation(location),
    onSuccess: invalidate,
  });
  const remove = useMutation({
    mutationFn: (location: UploadLocation) => removeFavoriteLocation(location),
    onSuccess: invalidate,
  });
  return { addFavorite: add, removeFavorite: remove };
}

const accessKey = (target: Pick<UploadTarget, 'type' | 'id'>) =>
  ['uploads', 'access', target.type, target.id] as const;

/** A target's access mode and allow-lists. */
export function useUploadAccess(target: Pick<UploadTarget, 'type' | 'id'>, enabled = true) {
  return useQuery({
    queryKey: accessKey(target),
    queryFn: () => getUploadAccess(target),
    enabled: enabled && !!target.id,
  });
}

/** Change a target's access mode; refreshes it and the caller's target list. */
export function useSetUploadAccess(target: Pick<UploadTarget, 'type' | 'id'>) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (mode: UploadAccessMode) => setUploadAccess(target, mode),
    onSettled: () => {
      void queryClient.invalidateQueries({ queryKey: accessKey(target) });
      void queryClient.invalidateQueries({ queryKey: TARGETS_KEY });
    },
  });
}

/** The aliases that point into one connector. */
export function useConnectorAliases(connectorId: string, enabled = true) {
  return useQuery({
    queryKey: ['uploads', 'aliases'] as const,
    queryFn: listUploadAliases,
    enabled: enabled && !!connectorId,
    select: (aliases) => aliases.filter((a) => a.connectorId === connectorId),
  });
}
