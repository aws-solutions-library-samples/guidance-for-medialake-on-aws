/**
 * DashboardGrid Component
 *
 * Main grid container using react-grid-layout for widget arrangement.
 *
 * View mode renders from the active dashboard (server state). Edit mode
 * renders from the edit draft. Drag/resize/onLayoutChange are gated
 * behind edit mode so the view-mode grid remains static.
 */

import { useCallback, useEffect, useMemo, useRef } from 'react';
import { ResponsiveGridLayout, useContainerWidth, verticalCompactor } from 'react-grid-layout';
import type { Layout, ResponsiveLayouts, LayoutItem as RGLLayoutItem } from 'react-grid-layout';
import { QueryErrorResetBoundary } from '@tanstack/react-query';
import { DynamicIcon } from '@/shared/utils/iconMap';
import { clsx } from 'clsx';
import { Skeleton } from '@/shared/components/ui/primitives';
import { FeatureErrorBoundary } from '@/shared/components/errors/FeatureErrorBoundary';
import { WidgetContainer } from './WidgetContainer';
import { WidgetFilterSlot } from './WidgetFilterSlot';
import { WidgetSettingsPopover } from './WidgetSettingsPopover';
import { extractNumericConfigFields } from '../utils/configSchema';
import { WidgetNoAccess } from './WidgetNoAccess';
import { ExpandedWidgetModal } from './ExpandedWidgetModal';
import { FavoritesWidget } from './widgets/FavoritesWidget';
import { SharedCollectionsWidget } from './widgets/SharedCollectionsWidget';
import { MyCollectionsWidget } from './widgets/MyCollectionsWidget';
import { RecentAssetsWidget } from './widgets/RecentAssetsWidget';
import { MyRecentAssetsWidget } from './widgets/MyRecentAssetsWidget';
import { WorkflowStatusWidget } from './widgets/WorkflowStatusWidget';
import { MyReviewsWidget } from './widgets/MyReviewsWidget';
import {
  useDashboardActions,
  useExpandedWidgetId,
  useIsEditMode,
  useWidgetFilters,
  useDraft,
  WIDGET_DEFINITIONS,
} from '../store/dashboardStore';
import { useWidgetDefinitions, useActiveDashboard } from '../api';
import {
  useWidgetFilterPersistence,
  getPersistedWidgetFilters,
} from '../hooks/useWidgetFilterPersistence';
import { normalizeFilterSchema } from '../utils/normalizeFilterSchema';
import { widgetTitle as resolveWidgetTitle } from '../utils/widgetDisplay';
import { useI18n } from '@/i18n';
import type { WidgetType, WidgetInstance, LayoutItem, DashboardLayout } from '../types';

// Import react-grid-layout styles
import 'react-grid-layout/css/styles.css';

// Breakpoint configuration
const BREAKPOINTS = { lg: 1200, md: 996, sm: 768 };
const COLS = { lg: 12, md: 6, sm: 1 };
const ROW_HEIGHT = 80;
const MARGIN: [number, number] = [16, 16];

interface DashboardGridProps {
  className?: string;
}

/**
 * Render the appropriate widget component based on type
 */
function renderWidget(type: WidgetType, widgetId: string) {
  switch (type) {
    case 'favorites':
      return <FavoritesWidget widgetId={widgetId} />;
    case 'shared-collections':
      return <SharedCollectionsWidget widgetId={widgetId} />;
    case 'my-collections':
      return <MyCollectionsWidget widgetId={widgetId} />;
    case 'recent-assets':
      return <RecentAssetsWidget widgetId={widgetId} />;
    case 'my-recent-assets':
      return <MyRecentAssetsWidget widgetId={widgetId} />;
    case 'workflow-status':
      return <WorkflowStatusWidget widgetId={widgetId} />;
    case 'my-reviews':
      return <MyReviewsWidget widgetId={widgetId} />;
    default:
      return null;
  }
}

/**
 * Skeleton shown in a widget body while the server definitions catalog is
 * loading — we cannot know yet whether the user has access to the widget's
 * data source, so we hold off rendering the live widget (and its data hooks).
 */
function WidgetLoadingSkeleton() {
  return (
    <div className="h-full p-4 space-y-3">
      {Array.from({ length: 4 }).map((_, i) => (
        <Skeleton key={i} variant="rectangular" height="44px" />
      ))}
    </div>
  );
}

/**
 * Get icon for widget type
 */
function getWidgetIcon(type: WidgetType) {
  const definition = WIDGET_DEFINITIONS[type] as
    (typeof WIDGET_DEFINITIONS)[WidgetType] | undefined;
  return <DynamicIcon icon={definition?.icon ?? 'heroicons:squares-2x2'} className="w-5 h-5" />;
}

export function DashboardGrid({ className }: DashboardGridProps) {
  const { t } = useI18n('dashboard');
  const { width, containerRef, mounted } = useContainerWidth();
  const isEditMode = useIsEditMode();
  const actions = useDashboardActions();
  const expandedWidgetId = useExpandedWidgetId();
  const { data: definitions, isLoading: isDefinitionsLoading } = useWidgetDefinitions();
  const { data: activeDashboard } = useActiveDashboard();
  const widgetFilters = useWidgetFilters();
  const draft = useDraft();
  const { saveWidgetFilter } = useWidgetFilterPersistence({ activeDashboard });

  // Resolve the effective widgets and layouts: draft during edit mode,
  // otherwise the active dashboard from server state.
  const { widgets, layouts: effectiveLayouts } = useMemo((): {
    widgets: WidgetInstance[];
    layouts: DashboardLayout['layouts'];
  } => {
    if (isEditMode && draft) {
      return { widgets: draft.widgets, layouts: draft.layouts };
    }
    if (activeDashboard) {
      return {
        widgets: activeDashboard.widgets as WidgetInstance[],
        layouts: activeDashboard.layouts,
      };
    }
    return { widgets: [], layouts: { lg: [], md: [], sm: [] } };
  }, [isEditMode, draft, activeDashboard]);

  // Resolve the current filter values for a widget: session filters
  // (governance tier) take precedence over persisted config filters.
  const getWidgetFilters = useCallback(
    (widgetId: string): Record<string, unknown> => {
      if (widgetFilters[widgetId]) return widgetFilters[widgetId];
      const widget =
        draft?.widgets.find((w) => w.id === widgetId) ??
        activeDashboard?.widgets.find((w) => w.id === widgetId);
      return widget ? getPersistedWidgetFilters(widget) : {};
    },
    [widgetFilters, draft, activeDashboard]
  );

  // Get the expanded widget's type
  const expandedWidget = useMemo(() => {
    if (!expandedWidgetId) return null;
    return widgets.find((w) => w.id === expandedWidgetId);
  }, [expandedWidgetId, widgets]);

  // Convert layout to react-grid-layout format
  const layouts = useMemo(
    () => ({
      lg: effectiveLayouts.lg.map((item) => ({ ...item })),
      md: effectiveLayouts.md.map((item) => ({ ...item })),
      sm: effectiveLayouts.sm.map((item) => ({ ...item })),
    }),
    [effectiveLayouts]
  );

  // Track last committed layouts to prevent infinite update loops.
  // react-grid-layout fires onLayoutChange on every render; without this
  // guard the cycle is: onLayoutChange → updateLayouts → new state → re-render → onLayoutChange …
  const lastLayoutsRef = useRef(effectiveLayouts);
  useEffect(() => {
    lastLayoutsRef.current = effectiveLayouts;
  }, [effectiveLayouts]);

  // Handle layout change from drag/resize (only active in edit mode)
  const handleLayoutChange = useCallback(
    (currentLayout: Layout, allLayouts: ResponsiveLayouts<string>) => {
      if (!isEditMode) return;

      // Convert readonly Layout to mutable LayoutItem[]
      const toMutableLayout = (items: readonly RGLLayoutItem[]): LayoutItem[] =>
        items.map((item) => ({ ...item }));

      const newLayouts = {
        lg: toMutableLayout(allLayouts.lg || currentLayout),
        md: toMutableLayout(allLayouts.md || currentLayout),
        sm: toMutableLayout(allLayouts.sm || currentLayout),
      };

      // Shallow-compare each breakpoint to avoid no-op updates that cause infinite loops
      const prev = lastLayoutsRef.current;
      const isEqual = (['lg', 'md', 'sm'] as const).every((bp) => {
        const a = prev[bp];
        const b = newLayouts[bp];
        if (a.length !== b.length) return false;
        return a.every((item, idx) => {
          const other = b[idx];
          return (
            item.i === other.i &&
            item.x === other.x &&
            item.y === other.y &&
            item.w === other.w &&
            item.h === other.h
          );
        });
      });

      if (!isEqual) {
        actions.updateLayouts(newLayouts);
      }
    },
    [actions, isEditMode]
  );

  // Handle widget expand
  const handleExpand = useCallback(
    (widgetId: string) => {
      actions.setExpandedWidget(widgetId);
    },
    [actions]
  );

  // Handle widget refresh (placeholder - widgets handle their own refresh)
  // eslint-disable-next-line @typescript-eslint/no-unused-vars -- Parameter kept for API consistency
  const handleRefresh = useCallback((_widgetId: string) => {
    // Trigger refresh for specific widget
    // Individual widgets manage their own data refresh via React Query
  }, []);

  // Handle widget remove
  const handleRemove = useCallback(
    (widgetId: string) => {
      actions.removeWidgetFromDraft(widgetId);
    },
    [actions]
  );

  return (
    <div ref={containerRef} className={clsx('dashboard-grid w-full', className)}>
      {mounted && (
        <ResponsiveGridLayout
          className="layout"
          width={width}
          layouts={layouts}
          breakpoints={BREAKPOINTS}
          cols={COLS}
          rowHeight={ROW_HEIGHT}
          margin={MARGIN}
          containerPadding={[0, 0]}
          onLayoutChange={handleLayoutChange}
          dragConfig={{ handle: '.widget-drag-handle', enabled: isEditMode }}
          resizeConfig={{ enabled: isEditMode }}
          compactor={verticalCompactor}
        >
          {widgets.map((widget) => {
            // Server-driven filter slot: render dropdowns from the
            // definition's filterSchema (generic filter slot).
            const serverDefinition = definitions?.find((d) => d.type === widget.type);
            const definition = WIDGET_DEFINITIONS[widget.type] as
              (typeof WIDGET_DEFINITIONS)[WidgetType] | undefined;
            const widgetTitle = resolveWidgetTitle(
              t,
              widget.type,
              serverDefinition?.title ?? definition?.title
            );
            const filterSchema = serverDefinition?.filterSchema
              ? normalizeFilterSchema(serverDefinition.filterSchema)
              : undefined;
            const hasFilters = filterSchema && Object.keys(filterSchema).length > 0;

            const filterSlotElement = hasFilters ? (
              <WidgetFilterSlot
                filterSchema={filterSchema}
                currentFilters={getWidgetFilters(widget.id)}
                onFilterChange={(key, value) => saveWidgetFilter(widget.id, key, value)}
              />
            ) : undefined;

            // Schema-driven settings popover (numeric configSchema fields,
            // e.g. maxItems). Persists through the same plumbing as filters.
            const configFields = extractNumericConfigFields(serverDefinition?.configSchema);
            const settingsElement =
              configFields.length > 0 ? (
                <WidgetSettingsPopover
                  fields={configFields}
                  currentValues={{
                    ...(serverDefinition?.defaultConfig ?? {}),
                    ...(widget.config ?? {}),
                    ...getWidgetFilters(widget.id),
                  }}
                  onChange={(key, value) => saveWidgetFilter(widget.id, key, value)}
                />
              ) : undefined;

            const headerSlot =
              filterSlotElement || settingsElement ? (
                <>
                  {filterSlotElement}
                  {settingsElement}
                </>
              ) : undefined;

            // Until the definitions catalog resolves we cannot tell whether
            // the user has access to this widget's data source, so show a
            // skeleton instead of mounting the live widget. Once resolved,
            // a widget type missing from the catalog means the server
            // filtered it out (missing permission).
            const isCatalogPending = isDefinitionsLoading || !definitions;
            const hasAccess = !!definitions?.some((d) => d.type === widget.type);

            return (
              <div key={widget.id} className="widget-wrapper">
                <WidgetContainer
                  widgetId={widget.id}
                  title={widgetTitle}
                  icon={getWidgetIcon(widget.type)}
                  onExpand={() => handleExpand(widget.id)}
                  onRefresh={() => handleRefresh(widget.id)}
                  onRemove={isEditMode ? () => handleRemove(widget.id) : undefined}
                  isDraggable={isEditMode}
                  filterSlot={headerSlot}
                >
                  <QueryErrorResetBoundary>
                    {({ reset }) => (
                      <FeatureErrorBoundary feature={`Widget: ${widgetTitle}`} onReset={reset}>
                        {isCatalogPending ? (
                          <WidgetLoadingSkeleton />
                        ) : hasAccess ? (
                          renderWidget(widget.type, widget.id)
                        ) : (
                          <WidgetNoAccess />
                        )}
                      </FeatureErrorBoundary>
                    )}
                  </QueryErrorResetBoundary>
                </WidgetContainer>
              </div>
            );
          })}
        </ResponsiveGridLayout>
      )}

      {/* Expanded Widget Modal */}
      <ExpandedWidgetModal
        isOpen={!!expandedWidgetId}
        onClose={() => actions.setExpandedWidget(null)}
        widgetId={expandedWidgetId}
        widgetType={expandedWidget?.type || null}
      />

      {/* Custom styles for react-grid-layout */}
      <style>{`
          .react-grid-item.react-grid-placeholder {
            background: var(--drag-placeholder-bg);
            border: 2px dashed var(--drag-placeholder-border);
            border-radius: 12px;
            transition: all 200ms ease;
          }

          .react-grid-item > .react-resizable-handle {
            background: none;
          }

          .react-grid-item > .react-resizable-handle::after {
            content: '';
            position: absolute;
            right: 6px;
            bottom: 6px;
            width: 8px;
            height: 8px;
            border-right: 2px solid var(--drag-handle-color);
            border-bottom: 2px solid var(--drag-handle-color);
            border-radius: 0 0 2px 0;
          }

          .react-grid-item:hover > .react-resizable-handle::after {
            border-color: var(--drag-handle-hover-color);
          }

          .widget-wrapper {
            height: 100%;
          }

          .react-grid-item.resizing {
            z-index: 10;
          }

          .react-grid-item.react-draggable-dragging {
            z-index: 10;
            box-shadow: var(--shadow-glass-xl);
          }
        `}</style>
    </div>
  );
}
