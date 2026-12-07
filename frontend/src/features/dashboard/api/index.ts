/**
 * Dashboard API Module
 *
 * Barrel export for all dashboard API hooks, keys, and types.
 */

export { dashboardKeys, dashboardQueryKeys } from './keys';

export {
  useDashboards,
  useDashboardDetail,
  useCreateDashboard,
  useUpdateDashboard,
  useDeleteDashboard,
  useActiveDashboard,
  useWidgetDefinitions,
  useTenantStandard,
  useSaveTenantStandard,
  useDeleteTenantStandard,
  useSetDefaultDashboard,
  useResetDashboard,
  useDismissUpdate,
  dashboardHooks,
} from './hooks';

export type {
  Dashboard,
  ActiveDashboard,
  DashboardSource,
  DashboardSourceType,
  DashboardEnforcement,
  GoverningUpdate,
  ServerWidgetDefinition,
  FilterFieldSchema,
  CreateDashboardInput,
  UpdateDashboardInput,
  DashboardFilters,
  TenantStandard,
  TenantStandardInput,
  ApiLayoutItem,
  ApiWidgetInstance,
} from './types';
