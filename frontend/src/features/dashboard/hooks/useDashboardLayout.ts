/**
 * useDashboardLayout Hook
 *
 * Provides layout operations for the dashboard.
 */

import { useCallback, useMemo } from 'react';
import {
  useDashboardLayout as useLayout,
  useDashboardActions,
  WIDGET_DEFINITIONS,
} from '../store/dashboardStore';
import { useWidgetDefinitions } from '../api';
import type { WidgetType, WidgetDefinition } from '../types';

export function useDashboardLayout() {
  const layout = useLayout();
  const actions = useDashboardActions();
  const { data: serverDefinitions, isLoading: isDefinitionsLoading } = useWidgetDefinitions();

  // Get widget types currently in the layout
  const activeWidgetTypes = useMemo(() => {
    return new Set(layout.widgets.map((w) => w.type));
  }, [layout.widgets]);

  // Get available widgets: only widget types present in BOTH the server
  // catalog (which filters out types the user lacks permission for or that
  // are unavailable) AND the local code registry. While the catalog is
  // still loading, expose no widgets rather than falling back to the full
  // local list — that would briefly offer widgets the user cannot access.
  const availableWidgets = useMemo((): WidgetDefinition[] => {
    if (!serverDefinitions) return [];
    const serverTypes = new Set(serverDefinitions.map((d) => d.type));
    return Object.values(WIDGET_DEFINITIONS)
      .filter((def) => !activeWidgetTypes.has(def.type))
      .filter((def) => serverTypes.has(def.type));
  }, [activeWidgetTypes, serverDefinitions]);

  // Check if a widget type is in the layout
  const hasWidget = useCallback(
    (type: WidgetType): boolean => {
      return activeWidgetTypes.has(type);
    },
    [activeWidgetTypes]
  );

  // Get widget instance by ID
  const getWidget = useCallback(
    (widgetId: string) => {
      return layout.widgets.find((w) => w.id === widgetId);
    },
    [layout.widgets]
  );

  // Get widget definition by type
  const getWidgetDefinition = useCallback((type: WidgetType): WidgetDefinition => {
    return WIDGET_DEFINITIONS[type];
  }, []);

  // Add a widget, sourcing size constraints from the server definition when
  // available and falling back to the local WIDGET_DEFINITIONS table.
  const addWidget = useCallback(
    (type: WidgetType) => {
      const serverDef = serverDefinitions?.find((d) => d.type === type);
      actions.addWidget(
        type,
        serverDef
          ? {
              defaultSize: serverDef.defaultSize,
              minSize: serverDef.minSize,
              maxSize: serverDef.maxSize,
            }
          : undefined
      );
    },
    [actions, serverDefinitions]
  );

  return {
    layout,
    widgets: layout.widgets,
    layouts: layout.layouts,
    availableWidgets,
    isDefinitionsLoading,
    activeWidgetTypes,
    hasWidget,
    getWidget,
    getWidgetDefinition,
    addWidget,
    removeWidget: actions.removeWidget,
    resetToDefault: actions.resetToDefault,
    updateLayouts: actions.updateLayouts,
  };
}
