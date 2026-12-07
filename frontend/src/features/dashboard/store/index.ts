/**
 * Dashboard Store - Public Exports
 */

export {
  useDashboardStore,
  useDashboardActions,
  useDashboardLayout,
  useIsEditMode,
  useIsDirty,
  useDraft,
  useSaveStatus,
  useExpandedWidgetId,
  useIsWidgetSelectorOpen,
  useWidgetFilters,
  WIDGET_DEFINITIONS,
  DEFAULT_LAYOUT,
  saveSnapshot,
  loadSnapshot,
  clearSnapshot,
  saveLayoutToStorage,
  loadLayoutFromStorage,
  clearLayoutStorage,
} from './dashboardStore';

export type {
  SaveStatus,
  EditDraft,
  DashboardSnapshot,
  DashboardSnapshotScope,
  WidgetSizeConstraints,
} from './dashboardStore';
