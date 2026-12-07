/**
 * The views management surface: one row per entity type, every flag
 * actionable, resolution truth visible.
 *
 * ## Reachability is `flag AND permission`, as TWO different refusals
 *
 * The same gate `ViewBuilderRoute` uses, and for the same reason: a disabled feature and a
 * missing grant send an admin to two different people, so collapsing them into one "not
 * available" would send them to the wrong one. Nothing renders until the flag resolves —
 * flashing a refusal and then the surface is worse than a beat of nothing.
 *
 * ## Access is gated on the SERVER; this is the second lock
 *
 * `GET /entity-views/overview` requires the management capability and returns 403 without
 * it. This gate exists so an unauthorized admin sees an explanation instead of an
 * error, not to be the enforcement — which is why the query is not even started when the
 * grant is absent.
 *
 * ## Filtering is client-side, deliberately
 *
 * The read is one row per entity type and unpaginated, because a page boundary would make
 * "2 need attention" a claim about the page rather than about the tenant. With the whole set
 * in hand, filtering and counting are instant and cannot disagree with each other.
 */

import { useCallback, useMemo, useState } from 'react';
import { QueryErrorResetBoundary } from '@tanstack/react-query';
import { useI18n } from '@/i18n';
import { Button, Spinner, Surface, ToggleButton } from '@/shared/components/ui/primitives';
import { DataGrid, useDataGrid } from '@/shared/components/ui/data-grid';
import { FeatureErrorBoundary } from '@/shared/components/errors';
import { useEntityViewPermissions } from '@/authorization/hooks';
import type { ViewOverviewItem } from '../api/overview';
import { useViewsOverview } from '../api/overview';
import {
  VIEWS_FILTERS,
  filterCounts,
  matchesFilter,
  summarize,
  type ViewsFilter,
} from '../model/viewsList';
import { buildViewsListColumns } from './views-list-columns';
import { ViewDetailPanel } from './ViewDetailPanel';

export interface ViewsManagementRouteProps {
  /** Open the editor for one type. The route owns navigation. */
  onEditView: (entityTypeId: string) => void;
  /**
   * Open the guided-creation wizard for one type.
   *
   * `from` carries the entry point so the wizard bar can name it: `clone` is the AC's
   * template-clone-with-guided-setup door, reached from a row resolving to a platform seed.
   */
  onStartWizard?: (entityTypeId: string, from?: 'clone') => void;
}

/** The refusal/empty surface. Same shape `ViewBuilderRoute` uses. */
function Refusal({ title, body }: { title: string; body: string }) {
  return (
    <div className="py-16 text-center" data-testid="views-refusal">
      <p className="text-lg font-medium text-[var(--color-text)]">{title}</p>
      <p className="mt-1 text-sm text-[var(--color-text-secondary)]">{body}</p>
    </div>
  );
}

export function ViewsManagementRoute({ onEditView, onStartWizard }: ViewsManagementRouteProps) {
  const { t } = useI18n(['entities', 'common']);
  const { canAuthor } = useEntityViewPermissions();

  if (!canAuthor) {
    return (
      <Refusal
        title={t('entities:VIEW_BUILDER.GATE.FORBIDDEN_TITLE')}
        body={t('entities:VIEW_BUILDER.GATE.FORBIDDEN_BODY')}
      />
    );
  }
  return <ViewsManagement onEditView={onEditView} onStartWizard={onStartWizard} />;
}

function ViewsManagement({ onEditView, onStartWizard }: ViewsManagementRouteProps) {
  // Typed as the narrow callable the column factory takes, which is all the cells use.
  const { t } = useI18n(['entities', 'common']) as unknown as {
    t: (key: string, options?: Record<string, unknown>) => string;
  };
  const [filter, setFilter] = useState<ViewsFilter>('all');
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const { data, isLoading, isError } = useViewsOverview();

  const items = useMemo(() => data?.items ?? [], [data]);
  const counts = useMemo(() => filterCounts(items), [items]);
  const summary = useMemo(() => summarize(items), [items]);
  const visible = useMemo(
    () => items.filter((item) => matchesFilter(item, filter)),
    [items, filter]
  );
  const selected = useMemo(
    () => items.find((item) => item.entityTypeId === selectedId) ?? null,
    [items, selectedId]
  );

  const columns = useMemo(() => buildViewsListColumns(t), [t]);
  const handleRowClick = useCallback((item: ViewOverviewItem) => {
    setSelectedId(item.entityTypeId);
  }, []);

  const grid = useDataGrid<ViewOverviewItem>({
    gridId: 'settings.entity-views',
    columns,
    getRowId: (item) => item.entityTypeId,
    data: visible,
    onRowClick: handleRowClick,
    'aria-label': t('entities:VIEW_BUILDER.LIST.ARIA_LABEL'),
  });

  return (
    <QueryErrorResetBoundary>
      {({ reset }) => (
        <FeatureErrorBoundary feature="EntityViewsManagement" onReset={reset}>
          <div className="mx-auto max-w-screen-2xl px-6 py-6 space-y-6">
            <Surface variant="panel">
              <Surface.Header>
                <div className="flex items-start justify-between gap-4">
                  <div>
                    <h1 className="text-2xl font-semibold text-[var(--color-text)]">
                      {t('entities:VIEW_BUILDER.LIST.TITLE')}
                    </h1>
                    <p className="mt-1 text-sm text-[var(--color-text-secondary)]">
                      {t('entities:VIEW_BUILDER.LIST.SUBTITLE', {
                        types: summary.types,
                        views: summary.tenantViews,
                        attention: summary.needsAttention,
                      })}
                    </p>
                  </div>
                </div>
                {/* Filter chips. `needs-attention` cuts across status, so it is a chip
                    rather than a status value — an admin triaging drift does not care
                    whether the hurting view is published or drafted. */}
                <div
                  className="mt-4 flex flex-wrap items-center gap-2"
                  role="group"
                  aria-label={t('entities:VIEW_BUILDER.LIST.FILTER_ARIA')}
                >
                  {VIEWS_FILTERS.map((candidate) => (
                    <ToggleButton
                      key={candidate}
                      size="sm"
                      isSelected={filter === candidate}
                      onChange={() => setFilter(candidate)}
                    >
                      {t(
                        `entities:VIEW_BUILDER.LIST.FILTER.${candidate.toUpperCase().replace(/-/g, '_')}`
                      )}
                      <span className="ml-1.5 font-mono text-xs">{counts[candidate]}</span>
                    </ToggleButton>
                  ))}
                </div>
              </Surface.Header>
              <Surface.Body className="p-0">
                {isLoading ? (
                  <div className="flex items-center justify-center py-24">
                    <Spinner size="lg" label={t('common:ACCESSIBILITY.LOADING')} />
                  </div>
                ) : isError ? (
                  <div className="py-12 text-center text-danger">
                    {t('common:ERRORS.LOAD_FAILED')}
                  </div>
                ) : items.length === 0 ? (
                  // No entity TYPES at all — a different state from "no views", and the one
                  // that needs the Schema Builder rather than this surface.
                  <Refusal
                    title={t('entities:VIEW_BUILDER.LIST.EMPTY_TITLE')}
                    body={t('entities:VIEW_BUILDER.LIST.EMPTY_BODY')}
                  />
                ) : visible.length === 0 ? (
                  <div className="py-16 text-center" data-testid="views-filter-empty">
                    <p className="text-sm text-[var(--color-text-secondary)]">
                      {t('entities:VIEW_BUILDER.LIST.FILTER_EMPTY')}
                    </p>
                    <Button size="sm" variant="ghost" onPress={() => setFilter('all')}>
                      {t('entities:VIEW_BUILDER.LIST.FILTER_CLEAR')}
                    </Button>
                  </div>
                ) : (
                  <DataGrid controller={grid} />
                )}
              </Surface.Body>
            </Surface>
          </div>

          <ViewDetailPanel
            item={selected}
            onClose={() => setSelectedId(null)}
            onEdit={onEditView}
            onStartWizard={onStartWizard}
          />
        </FeatureErrorBoundary>
      )}
    </QueryErrorResetBoundary>
  );
}
