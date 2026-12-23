/**
 * Team Assignment Hooks
 *
 * Hooks for managing team assignments to permission sets
 * and viewing effective permissions for a team.
 */

import { useQuery } from '@tanstack/react-query';
import { createFlexibleActionMutation, api, type ApiResponse } from '@/shared/api';
import type { TeamAssignment } from '../types';
import { permissionSetKeys } from './usePermissionSetHooks';

export function usePermissionSetTeams(permissionSetId: string | undefined) {
  return useQuery({
    queryKey: permissionSetKeys.custom(`${permissionSetId}/teams`),
    queryFn: async () => {
      // The route answers `{ permissionSetId, teams: string[] }`: bare team ids, no
      // `assignedBy` or `assignedAt` (the set's GSI2 rows carry only the id).
      const response = await api.get<ApiResponse<{ teams?: string[] }>>(
        `permissions/${permissionSetId}/teams`
      );
      return (response.data?.teams ?? []).map((teamName): TeamAssignment => ({
        teamName,
        assignedBy: '',
        assignedAt: '',
      }));
    },
    enabled: !!permissionSetId,
  });
}

export const useAssignTeam = createFlexibleActionMutation<
  TeamAssignment,
  { permissionSetId: string; teamName: string }
>({
  name: 'AssignTeam',
  basePath: 'permissions/{permissionSetId}',
  action: 'teams',
  transformResponse: (response) => (response as ApiResponse<TeamAssignment>).data,
  invalidateKeys: (
    _qc: unknown,
    { permissionSetId }: { permissionSetId: string; teamName: string }
  ) => [[...permissionSetKeys.custom(`${permissionSetId}/teams`)]],
});

export const useUnassignTeam = createFlexibleActionMutation<
  void,
  { permissionSetId: string; teamName: string }
>({
  name: 'UnassignTeam',
  basePath: 'permissions/{permissionSetId}/teams/{teamName}',
  method: 'DELETE',
  invalidateKeys: (
    _qc: unknown,
    { permissionSetId }: { permissionSetId: string; teamName: string }
  ) => [[...permissionSetKeys.custom(`${permissionSetId}/teams`)]],
});

export interface EffectivePermissionsResponse {
  permissionSetId: string;
  permissionSetName: string;
  /** Sorted list of granted permission strings (e.g. "assets:read"). */
  effectivePermissions: string[];
  totalPermissions: number;
}

export function useEffectivePermissions(permissionSetId: string | undefined) {
  return useQuery({
    queryKey: permissionSetKeys.custom(`${permissionSetId}/effective`),
    queryFn: async () => {
      const response = await api.get<ApiResponse<EffectivePermissionsResponse>>(
        `permissions/${permissionSetId}/effective`
      );
      // The endpoint returns { permissionSetId, effectivePermissions: [...], ... }
      // — hand the panel the LIST of granted permission strings.
      return response.data?.effectivePermissions ?? [];
    },
    enabled: !!permissionSetId,
  });
}
