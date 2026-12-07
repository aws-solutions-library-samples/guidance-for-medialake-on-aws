/**
 * DashboardContext
 *
 * Provides dashboard-wide state and actions to widgets.
 */

import { createContext, useContext, useCallback, useState, type ReactNode } from 'react';

interface DashboardContextValue {
  // Expanded widget state
  expandedWidgetId: string | null;
  setExpandedWidget: (widgetId: string | null) => void;

  // Refresh handlers
  refreshWidget: (widgetId: string) => void;
  registerRefreshHandler: (widgetId: string, handler: () => void) => void;
  unregisterRefreshHandler: (widgetId: string) => void;
}

const DashboardContext = createContext<DashboardContextValue | null>(null);

interface DashboardProviderProps {
  children: ReactNode;
}

export function DashboardProvider({ children }: DashboardProviderProps) {
  const [expandedWidgetId, setExpandedWidgetId] = useState<string | null>(null);
  const [refreshHandlers, setRefreshHandlers] = useState<Map<string, () => void>>(new Map());

  const setExpandedWidget = useCallback((widgetId: string | null) => {
    setExpandedWidgetId(widgetId);
  }, []);

  const refreshWidget = useCallback(
    (widgetId: string) => {
      const handler = refreshHandlers.get(widgetId);
      if (handler) {
        handler();
      }
    },
    [refreshHandlers]
  );

  const registerRefreshHandler = useCallback((widgetId: string, handler: () => void) => {
    setRefreshHandlers((prev) => {
      const next = new Map(prev);
      next.set(widgetId, handler);
      return next;
    });
  }, []);

  const unregisterRefreshHandler = useCallback((widgetId: string) => {
    setRefreshHandlers((prev) => {
      const next = new Map(prev);
      next.delete(widgetId);
      return next;
    });
  }, []);

  const value: DashboardContextValue = {
    expandedWidgetId,
    setExpandedWidget,
    refreshWidget,
    registerRefreshHandler,
    unregisterRefreshHandler,
  };

  return <DashboardContext.Provider value={value}>{children}</DashboardContext.Provider>;
}

export function useDashboardContext() {
  const context = useContext(DashboardContext);
  if (!context) {
    throw new Error('useDashboardContext must be used within a DashboardProvider');
  }
  return context;
}
