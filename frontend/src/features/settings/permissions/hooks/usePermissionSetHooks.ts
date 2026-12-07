/**
 * Permission Set CRUD Hooks
 *
 * Uses createResourceHooks factory for standard CRUD operations,
 * plus custom hooks for restore and registry.
 */

import { useQuery } from '@tanstack/react-query';
import {
  createResourceHooks,
  createQueryKeys,
  createFlexibleActionMutation,
  api,
  type ApiResponse,
} from '@/shared/api';
import type {
  PermissionSet,
  CreatePermissionSetInput,
  UpdatePermissionSetInput,
  PermissionSetFilters,
  PermissionRegistry,
} from '../types';

// Query keys
export const permissionSetKeys = createQueryKeys<PermissionSetFilters>('permissions');

// CRUD hooks via factory
const permissionSetHooks = createResourceHooks<
  PermissionSet,
  CreatePermissionSetInput,
  UpdatePermissionSetInput,
  PermissionSetFilters
>({
  name: 'PermissionSet',
  basePath: 'permissions',
  keys: permissionSetKeys,
  keyField: 'permissionSetId',
  staleTime: 5 * 60 * 1000,
});

export const usePermissionSets = permissionSetHooks.useList;
export const usePermissionSet = permissionSetHooks.useDetail;
export const useCreatePermissionSet = permissionSetHooks.useCreate;
export const useUpdatePermissionSet = permissionSetHooks.useUpdate;
export const useDeletePermissionSet = permissionSetHooks.useDelete;

// Restore (PUT /permissions/{id}/restore)
export const useRestorePermissionSet = createFlexibleActionMutation<PermissionSet, { id: string }>({
  name: 'RestorePermissionSet',
  basePath: 'permissions/{id}',
  action: 'restore',
  method: 'PUT',
  transformResponse: (response) => (response as ApiResponse<PermissionSet>).data,
  invalidateKeys: (_queryClient: unknown, { id }: { id: string }) => [
    [...permissionSetKeys.detail(id)],
    [...permissionSetKeys.lists()],
  ],
});

// Permission Registry (GET /permissions/registry)
export function usePermissionRegistry() {
  return useQuery({
    queryKey: permissionSetKeys.custom('registry'),
    queryFn: async () => {
      const response = await api.get<ApiResponse<PermissionRegistry>>('permissions/registry');
      return response.data;
    },
    staleTime: 30 * 60 * 1000,
  });
}
