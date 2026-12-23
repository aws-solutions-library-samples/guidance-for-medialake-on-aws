/**
 * Dashboard API Hooks
 *
 * TanStack Query hooks for dashboard server state: CRUD, active dashboard,
 * widget definitions, and action mutations (set-default, reset, dismiss-update).
 */

import { useEffect, useRef } from 'react';
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import {
  api,
  createResourceHooks,
  createFlexibleActionMutation,
  type ApiResponse,
} from '@/shared/api';
import { useAuthUser } from '@/features/auth';
import { usePermission } from '@/authorization';
import { logger } from '@/utils/logger';
import { saveSnapshot, loadSnapshot } from '../store/dashboardStore';
import { dashboardKeys, dashboardQueryKeys } from './keys';
import type {
  Dashboard,
  ActiveDashboard,
  ServerWidgetDefinition,
  CreateDashboardInput,
  UpdateDashboardInput,
  DashboardFilters,
  TenantStandard,
  TenantStandardInput,
} from './types';
import type { WidgetType } from '../types';

// CRUD Hooks (via factory)

const hooks = createResourceHooks<
  Dashboard,
  CreateDashboardInput,
  UpdateDashboardInput,
  DashboardFilters
>({
  name: 'Dashboard',
  basePath: 'dashboards',
  keys: dashboardKeys,
  keyField: 'dashboardId',
  // The dashboards backend registers PUT /dashboards/{id} (no PATCH); the
  // fail-closed edge authorizer 403s a PATCH before it reaches the handler.
  updateMethod: 'put',
  staleTime: 30 * 1000,
});

export const useDashboards = hooks.useList;
export const useDashboardDetail = hooks.useDetail;
export const useCreateDashboard = hooks.useCreate;
export const useUpdateDashboard = hooks.useUpdate;
export const useDeleteDashboard = hooks.useDelete;
export const dashboardHooks = hooks;

// Active Dashboard (GET /dashboards/active)

export function useActiveDashboard() {
  const queryClient = useQueryClient();
  const user = useAuthUser();
  const userId = user?.id.trim() ?? '';
  const tenantId = user?.tenantId.trim() ?? '';
  const snapshotScope = userId && tenantId ? { userId, tenantId } : null;
  const queryKey = dashboardQueryKeys.active(userId, tenantId);
  const previousIdentityRef = useRef<{ userId: string; tenantId: string } | null>(null);
  const snapshot = loadSnapshot(snapshotScope);

  useEffect(() => {
    const previous = previousIdentityRef.current;
    if (previous && (previous.userId !== userId || previous.tenantId !== tenantId)) {
      const previousKey = dashboardQueryKeys.active(previous.userId, previous.tenantId);
      void queryClient.cancelQueries({ queryKey: previousKey, exact: true });
      queryClient.removeQueries({ queryKey: previousKey, exact: true });
    }
    previousIdentityRef.current = { userId, tenantId };
  }, [queryClient, userId, tenantId]);

  return useQuery<ActiveDashboard>({
    queryKey,
    enabled: Boolean(snapshotScope),
    queryFn: async ({ signal }) => {
      const response = await api.get<ApiResponse<ActiveDashboard>>('dashboards/active', { signal });
      const data = response.data;

      saveSnapshot(
        {
          dashboardId: data.dashboardId,
          widgets: data.widgets.map((w) => ({
            id: w.id,
            type: w.type as WidgetType,
            config: w.config,
          })),
          layouts: data.layouts,
        },
        snapshotScope
      );

      return data;
    },
    staleTime: 30 * 1000,
    placeholderData: snapshot
      ? ({
          dashboardId: snapshot.dashboardId,
          name: '',
          widgets: snapshot.widgets,
          layouts: snapshot.layouts,
          source: 'user',
          enforcement: { allowUserCustomization: true },
          governingUpdate: null,
          isDefault: true,
          version: 0,
        } as unknown as ActiveDashboard)
      : undefined,
  });
}

// Widget Definitions Catalog (GET /dashboards/widgets/definitions)

export function useWidgetDefinitions() {
  // A user without `dashboards:read` (an Agents-only user) gets a 403 from the edge: do not ask.
  const { can } = usePermission();
  return useQuery<ServerWidgetDefinition[]>({
    queryKey: dashboardQueryKeys.definitions(),
    enabled: can('read', 'Dashboard'),
    queryFn: async () => {
      const response = await api.get<ApiResponse<{ items: ServerWidgetDefinition[] }>>(
        'dashboards/widgets/definitions'
      );
      return response.data.items;
    },
    staleTime: 5 * 60 * 1000,
  });
}

// Tenant Standard (GET/PUT/DELETE /dashboards/tenant-standard)

export function useTenantStandard(enabled = true) {
  return useQuery<TenantStandard | null>({
    queryKey: dashboardQueryKeys.tenantStandard(),
    queryFn: async () => {
      // "Not configured" is an answer, not an error: the service returns `{ data: null }`
      // for a tenant with no standard, so the null is read directly.
      const response = await api.get<ApiResponse<TenantStandard | null>>(
        'dashboards/tenant-standard'
      );
      return response.data ?? null;
    },
    staleTime: 60 * 1000,
    enabled,
  });
}

export function useSaveTenantStandard() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (data: TenantStandardInput) => {
      const response = await api.put<ApiResponse<TenantStandard>>(
        'dashboards/tenant-standard',
        data
      );
      return response.data;
    },
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: dashboardQueryKeys.tenantStandard() });
      void queryClient.invalidateQueries({ queryKey: dashboardQueryKeys.activePrefix() });
      logger.info('[Dashboard] Tenant standard saved');
    },
  });
}

export function useDeleteTenantStandard() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async () => {
      await api.delete('dashboards/tenant-standard');
    },
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: dashboardQueryKeys.tenantStandard() });
      void queryClient.invalidateQueries({ queryKey: dashboardQueryKeys.activePrefix() });
      logger.info('[Dashboard] Tenant standard removed');
    },
  });
}

// Action Mutations

/**
 * POST /dashboards/{id}/set-default — switch to a different dashboard.
 */
export const useSetDefaultDashboard = createFlexibleActionMutation<Dashboard, { id: string }>({
  name: 'SetDefaultDashboard',
  basePath: 'dashboards/{id}',
  action: 'set-default',
  transformResponse: (response) => (response as ApiResponse<Dashboard>).data,
  // eslint-disable-next-line @typescript-eslint/no-unused-vars
  invalidateKeys: (_queryClient, _vars) => [
    [...dashboardQueryKeys.activePrefix()] as unknown[],
    [...dashboardKeys.lists()] as unknown[],
  ],
});

/**
 * POST /dashboards/reset — reset to the governing tier's latest version.
 */
export const useResetDashboard = createFlexibleActionMutation<
  ActiveDashboard,
  Record<string, never>
>({
  name: 'ResetDashboard',
  basePath: 'dashboards',
  action: 'reset',
  transformResponse: (response) => (response as ApiResponse<ActiveDashboard>).data,
  // eslint-disable-next-line @typescript-eslint/no-unused-vars
  invalidateKeys: (_queryClient, _vars) => [
    [...dashboardQueryKeys.activePrefix()] as unknown[],
    [...dashboardKeys.lists()] as unknown[],
  ],
});

/**
 * POST /dashboards/{id}/dismiss-update — dismiss the governing update banner.
 */
export const useDismissUpdate = createFlexibleActionMutation<void, { id: string }>({
  name: 'DismissUpdate',
  basePath: 'dashboards/{id}',
  action: 'dismiss-update',
  transformResponse: () => undefined,
  // eslint-disable-next-line @typescript-eslint/no-unused-vars
  invalidateKeys: (_queryClient, _vars) => [[...dashboardQueryKeys.activePrefix()] as unknown[]],
});
