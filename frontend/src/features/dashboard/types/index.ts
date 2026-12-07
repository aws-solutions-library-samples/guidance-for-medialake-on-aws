/**
 * Dashboard Feature - Type Definitions
 */

/**
 * Available widget types in the dashboard
 */
export type WidgetType =
  | 'favorites'
  | 'shared-collections'
  | 'my-collections'
  | 'recent-assets'
  | 'my-recent-assets'
  | 'workflow-status'
  | 'my-reviews';

/**
 * Definition of a widget type including its metadata and size constraints
 */
export interface WidgetDefinition {
  type: WidgetType;
  title: string;
  description: string;
  icon: string;
  defaultSize: { w: number; h: number };
  minSize: { w: number; h: number };
  maxSize: { w: number; h: number };
}

/**
 * Layout item representing a widget's position and size in the grid
 * Compatible with react-grid-layout's LayoutItem type
 */
export interface LayoutItem {
  i: string;
  x: number;
  y: number;
  w: number;
  h: number;
  minW?: number;
  minH?: number;
  maxW?: number;
  maxH?: number;
  static?: boolean;
  isDraggable?: boolean;
  isResizable?: boolean;
}

/**
 * Instance of a widget in the dashboard
 */
export interface WidgetInstance {
  id: string; // Unique instance ID
  type: WidgetType; // Widget type
  config?: Record<string, unknown>; // Widget-specific configuration
}

/**
 * Complete dashboard layout configuration
 */
export interface DashboardLayout {
  version: number; // Schema version for migrations
  widgets: WidgetInstance[];
  layouts: {
    lg: LayoutItem[];
    md: LayoutItem[];
    sm: LayoutItem[];
  };
}

/**
 * @deprecated Use DashboardEditState from the store module.
 * Kept for backward compatibility during migration.
 */
export interface DashboardState {
  layout: DashboardLayout;
  isEditMode: boolean;
  expandedWidgetId: string | null;
  isWidgetSelectorOpen: boolean;
}

/**
 * @deprecated Use DashboardEditActions from the store module.
 * Kept for backward compatibility during migration.
 */
export interface DashboardActions {
  setLayout: (layout: DashboardLayout) => void;
  updateLayoutItem: (itemId: string, updates: Partial<LayoutItem>) => void;
  updateLayouts: (layouts: DashboardLayout['layouts']) => void;
  addWidget: (type: WidgetType) => void;
  removeWidget: (widgetId: string) => void;
  resetToDefault: () => void;
  setExpandedWidget: (widgetId: string | null) => void;
  toggleWidgetSelector: () => void;
  setEditMode: (isEditMode: boolean) => void;
  saveLayout: () => void;
  loadLayout: () => void;
}

/**
 * Props for base widget components
 */
export interface BaseWidgetProps {
  widgetId: string;
  onDataLoad?: () => void;
  onError?: (error: Error) => void;
}

/**
 * Props for WidgetContainer component
 */
export interface WidgetContainerProps {
  widgetId: string;
  title: string;
  icon: React.ReactNode;
  children: React.ReactNode;
  onExpand?: () => void;
  onRefresh?: () => void;
  onRemove?: () => void;
  isLoading?: boolean;
  isExpanded?: boolean;
  /** Whether the header acts as a drag handle (edit mode only). */
  isDraggable?: boolean;
  filterSlot?: React.ReactNode;
  className?: string;
}

/**
 * Props for WidgetHeader component
 */
export interface WidgetHeaderProps {
  title: string;
  icon: React.ReactNode;
  onExpand?: () => void;
  onRefresh?: () => void;
  onRemove?: () => void;
  isLoading?: boolean;
  isDraggable?: boolean;
  filterSlot?: React.ReactNode;
  className?: string;
}

/**
 * Props for WidgetSelector component
 */
export interface WidgetSelectorProps {
  isOpen: boolean;
  onClose: () => void;
  availableWidgets: WidgetDefinition[];
  onAddWidget: (widgetType: WidgetType) => void;
}

/**
 * Props for EmptyState component
 */
export interface EmptyStateProps {
  icon?: React.ReactNode;
  title: string;
  description?: string;
  action?: {
    label: string;
    onClick: () => void;
  };
  className?: string;
}

/**
 * Responsive breakpoint configuration
 */
export interface BreakpointConfig {
  lg: number;
  md: number;
  sm: number;
}

/**
 * Column configuration per breakpoint
 */
export interface ColumnConfig {
  lg: number;
  md: number;
  sm: number;
}
