/**
 * Dashboard Feature - Public Exports
 *
 * This module exports all public components, hooks, and types
 * for the dashboard feature.
 */

// Components
export { DashboardGrid } from './components/DashboardGrid';
export { DashboardControlBar } from './components/DashboardControlBar';
export { DashboardSwitcher } from './components/DashboardSwitcher';
export { UpdateBanner } from './components/UpdateBanner';
export { AdminMenu } from './components/AdminMenu';
export { SaveIndicator } from './components/SaveIndicator';
export { WidgetContainer } from './components/WidgetContainer';
export { WidgetHeader } from './components/WidgetHeader';
export { WidgetSelector } from './components/WidgetSelector';
export { EmptyState } from './components/EmptyState';

// Widgets
export {
  FavoritesWidget,
  SharedCollectionsWidget,
  MyCollectionsWidget,
  RecentAssetsWidget,
  MyRecentAssetsWidget,
  WorkflowStatusWidget,
} from './components/widgets';

// Hooks
export { useDashboardLayout } from './hooks/useDashboardLayout';
export { useAutoSaveDashboard } from './hooks/useAutoSaveDashboard';
export { useCopyOnWrite } from './hooks/useCopyOnWrite';
export { useDashboardRealtime } from './hooks/useDashboardRealtime';
export { useWidgetFilterPersistence } from './hooks/useWidgetFilterPersistence';
export { useWidgetConfig } from './hooks/useWidgetConfig';

// API
export {
  useActiveDashboard,
  useDashboards,
  useCreateDashboard,
  useUpdateDashboard,
  useDeleteDashboard,
  useWidgetDefinitions,
  useSetDefaultDashboard,
  useResetDashboard,
  useDismissUpdate,
  useTenantStandard,
  useSaveTenantStandard,
  useDeleteTenantStandard,
  dashboardKeys,
  dashboardQueryKeys,
} from './api';

export type {
  Dashboard,
  ActiveDashboard,
  DashboardSource,
  DashboardSourceType,
  DashboardEnforcement,
  GoverningUpdate,
  ServerWidgetDefinition,
  CreateDashboardInput,
  UpdateDashboardInput,
  TenantStandard,
  TenantStandardInput,
} from './api';

// Store
export {
  useDashboardStore,
  useDashboardActions,
  useIsEditMode,
  useDraft,
  useSaveStatus,
  useExpandedWidgetId,
  useIsWidgetSelectorOpen,
  useWidgetFilters,
  WIDGET_DEFINITIONS,
  saveSnapshot,
  loadSnapshot,
  clearSnapshot,
} from './store/dashboardStore';

export type { SaveStatus, EditDraft, DashboardSnapshot } from './store/dashboardStore';

// Types
export type {
  WidgetType,
  WidgetDefinition,
  LayoutItem,
  DashboardLayout,
  WidgetInstance,
  BaseWidgetProps,
  WidgetContainerProps,
  WidgetHeaderProps,
  WidgetSelectorProps,
  EmptyStateProps,
} from './types';

// Context
export { DashboardProvider, useDashboardContext } from './contexts/DashboardContext';
