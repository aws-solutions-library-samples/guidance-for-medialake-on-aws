/**
 * ExpandedWidgetModal Component
 *
 * Full-screen modal view for expanded widgets. Mirrors the per-widget gating
 * that DashboardGrid applies so the expanded view honors the same guarantees:
 * - no-access widgets render <WidgetNoAccess/> instead of a raw error
 * - each widget is wrapped in a FeatureErrorBoundary so a throw is contained
 *   to the modal body rather than crashing the dashboard
 */

import { Button, Dialog, Skeleton } from '@/shared/components/ui/primitives';
import { X } from 'lucide-react';
import { QueryErrorResetBoundary } from '@tanstack/react-query';
import { useI18n } from '@/i18n';
import { DynamicIcon } from '@/shared/utils/iconMap';
import { clsx } from 'clsx';
import { FeatureErrorBoundary } from '@/shared/components/errors/FeatureErrorBoundary';
import { FavoritesWidget } from './widgets/FavoritesWidget';
import { SharedCollectionsWidget } from './widgets/SharedCollectionsWidget';
import { MyCollectionsWidget } from './widgets/MyCollectionsWidget';
import { RecentAssetsWidget } from './widgets/RecentAssetsWidget';
import { MyRecentAssetsWidget } from './widgets/MyRecentAssetsWidget';
import { WorkflowStatusWidget } from './widgets/WorkflowStatusWidget';
import { MyReviewsWidget } from './widgets/MyReviewsWidget';
import { WidgetNoAccess } from './WidgetNoAccess';
import { useWidgetDefinitions } from '../api';
import { WIDGET_DEFINITIONS } from '../store/dashboardStore';
import {
  widgetTitle as resolveWidgetTitle,
  widgetDescription as resolveWidgetDescription,
} from '../utils/widgetDisplay';
import type { WidgetType } from '../types';

interface ExpandedWidgetModalProps {
  isOpen: boolean;
  onClose: () => void;
  widgetId: string | null;
  widgetType: WidgetType | null;
}

/**
 * Render the appropriate widget component based on type
 */
function renderWidget(type: WidgetType | null, widgetId: string) {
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

/** Skeleton shown while the widget-definitions catalog is still loading. */
function ExpandedWidgetSkeleton() {
  return (
    <div className="h-full p-4 space-y-3">
      {Array.from({ length: 6 }).map((_, i) => (
        <Skeleton key={i} variant="rectangular" height="44px" />
      ))}
    </div>
  );
}

export function ExpandedWidgetModal({
  isOpen,
  onClose,
  widgetId,
  widgetType,
}: ExpandedWidgetModalProps) {
  const { t } = useI18n(['dashboard', 'common']);
  const { data: definitions, isLoading: isCatalogLoading } = useWidgetDefinitions();

  if (!widgetType || !widgetId) return null;

  const definition = WIDGET_DEFINITIONS[widgetType];
  // Access is determined by the server catalog (permission- and
  // availability-filtered), exactly as in DashboardGrid.
  const hasAccess = !!definitions?.some((d) => d.type === widgetType);

  return (
    <Dialog
      isOpen={isOpen}
      onClose={onClose}
      size="lg"
      aria-label={resolveWidgetTitle(t, widgetType, definition.title)}
    >
      {/* The Dialog primitive owns the padding (p-6); these sections add none. */}
      <div className="flex items-center gap-3">
        <div className="flex items-center gap-3 flex-1">
          <div
            className={clsx(
              'flex items-center justify-center w-10 h-10 rounded-xl',
              'bg-primary/10 text-primary'
            )}
          >
            <DynamicIcon icon={definition.icon} className="w-6 h-6" />
          </div>
          <div>
            <h2 className="text-xl font-semibold text-text">
              {resolveWidgetTitle(t, widgetType, definition.title)}
            </h2>
            <p className="text-sm text-text-secondary">
              {resolveWidgetDescription(t, widgetType, definition.description)}
            </p>
          </div>
        </div>
        <Button
          isIconOnly
          variant="ghost"
          className="flex-shrink-0"
          onPress={onClose}
          aria-label={t('common:ACCESSIBILITY.CLOSE_EXPANDED_VIEW')}
        >
          <X className="w-6 h-6" />
        </Button>
      </div>
      <div className="flex-1 overflow-auto pt-4">
        <div className="h-full min-h-[60vh]">
          <QueryErrorResetBoundary>
            {({ reset }) => (
              <FeatureErrorBoundary feature={`Widget: ${definition.title}`} onReset={reset}>
                {isCatalogLoading ? (
                  <ExpandedWidgetSkeleton />
                ) : hasAccess ? (
                  renderWidget(widgetType, widgetId)
                ) : (
                  <WidgetNoAccess />
                )}
              </FeatureErrorBoundary>
            )}
          </QueryErrorResetBoundary>
        </div>
      </div>
    </Dialog>
  );
}
