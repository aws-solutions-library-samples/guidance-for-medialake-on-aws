/**
 * User Assignment Hooks
 *
 * Hooks for managing user assignments to permission sets — the user-facing
 * side of the subject-type-agnostic assignment mechanism. Mirrors
 * `useTeamHooks` but targets the `permissions/{id}/users` routes.
 */

import { useQuery } from '@tanstack/react-query';
import { createFlexibleActionMutation, api, type ApiResponse } from '@/shared/api';
import { permissionSetKeys } from './usePermissionSetHooks';

/**
 * List the user ids (Cognito subs) assigned a permission set.
 *
 * The backend returns `{ users: string[] }` under `data`.
 */
export function usePermissionSetUsers(permissionSetId: string | undefined) {
  return useQuery({
    queryKey: permissionSetKeys.custom(`${permissionSetId}/users`),
    queryFn: async () => {
      const response = await api.get<ApiResponse<{ users: string[] }>>(
        `permissions/${permissionSetId}/users`
      );
      return response.data.users;
    },
    enabled: !!permissionSetId,
  });
}

export const useAssignUser = createFlexibleActionMutation<
  { userId: string },
  { permissionSetId: string; userId: string }
>({
  name: 'AssignUser',
  basePath: 'permissions/{permissionSetId}',
  action: 'users',
  transformResponse: (response) => (response as ApiResponse<{ userId: string }>).data,
  invalidateKeys: (
    _qc: unknown,
    { permissionSetId }: { permissionSetId: string; userId: string }
  ) => [[...permissionSetKeys.custom(`${permissionSetId}/users`)]],
});

export const useUnassignUser = createFlexibleActionMutation<
  void,
  { permissionSetId: string; userId: string }
>({
  name: 'UnassignUser',
  basePath: 'permissions/{permissionSetId}/users/{userId}',
  method: 'DELETE',
  invalidateKeys: (
    _qc: unknown,
    { permissionSetId }: { permissionSetId: string; userId: string }
  ) => [[...permissionSetKeys.custom(`${permissionSetId}/users`)]],
});
