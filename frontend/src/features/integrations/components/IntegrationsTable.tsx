/**
 * IntegrationsTable
 *
 * Table component for displaying integrations with columns for name, type,
 * provider, auth method, status, health, and last updated date. Built on the
 * shared data-grid (`@/shared/components/ui/data-grid`); client-side sorting on
 * the data columns comes for free. Row click opens the integration detail view.
 *
 * Each row expands (P2 grid row-expansion) to an inline credentials panel
 * mirroring the `IntegrationDetail` view; credentials are masked in API
 * responses regardless.
 */

import { useCallback, useMemo } from 'react';
import { useI18n } from '@/i18n';
import { Spinner } from '@/shared/components/ui/primitives';
import { DataGrid, useDataGrid } from '@/shared/components/ui/data-grid';
import type { Integration, IntegrationFilters } from '../types';
import { useIntegrations } from '../api';
import { buildIntegrationColumns } from './integration-columns';
import { matchesFilters } from './IntegrationFilterBar';

// Props

interface IntegrationsTableProps {
  filters?: IntegrationFilters;
  /**
   * Free-text query applied client-side over name / display name / provider /
   * tags. Kept local because the list endpoint has no name query, so filtering
   * the fetched page avoids a round-trip per keystroke.
   */
  search?: string;
  onSelect?: (integration: Integration) => void;
}

// Component

export function IntegrationsTable({ filters, search = '', onSelect }: IntegrationsTableProps) {
  const { t } = useI18n(['integrations', 'common']);
  const { data: integrationsData, isLoading, error } = useIntegrations(filters);

  const columns = useMemo(() => buildIntegrationColumns(t), [t]);

  const integrations = useMemo<Integration[]>(() => {
    const rows = Array.isArray(integrationsData) ? integrationsData : [];
    if (!search.trim()) return rows;
    return rows.filter((row) => matchesFilters(row, { search, type: 'all', status: 'all' }));
  }, [integrationsData, search]);

  const hasQuery = search.trim().length > 0 || Boolean(filters?.type) || Boolean(filters?.status);

  const emptyState = useMemo(
    () => (
      <div className="py-16 text-center">
        <p className="text-lg font-medium text-[var(--color-text)]">
          {hasQuery ? t('EMPTY.NO_MATCHES_TITLE') : t('EMPTY.TITLE')}
        </p>
        <p className="text-sm text-[var(--color-text-secondary)] mt-1">
          {hasQuery ? t('EMPTY.NO_MATCHES_DESC') : t('EMPTY.DESC')}
        </p>
      </div>
    ),
    [t, hasQuery]
  );

  const loadingState = useMemo(
    () => (
      <div className="flex items-center justify-center py-24">
        <Spinner size="lg" />
      </div>
    ),
    []
  );

  const features = useMemo(() => ({ expansion: true }), []);

  // Inline credentials panel — mirrors the IntegrationDetail "Credentials" block.
  const renderCredentials = useCallback(
    (integration: Integration) => {
      const entries = Object.entries(integration.credentials ?? {});
      return (
        <div className="space-y-1">
          <p className="text-xs font-semibold uppercase tracking-wide text-[var(--color-text-secondary)] mb-1">
            {t('DETAIL.CREDENTIALS')}
          </p>
          {entries.length > 0 ? (
            entries.map(([key, value]) => (
              <div key={key} className="flex items-center gap-2">
                <span className="text-xs font-mono text-[var(--color-text-secondary)]">{key}:</span>
                <span className="text-xs font-mono text-[var(--color-text)]">{value}</span>
              </div>
            ))
          ) : (
            <span className="text-sm italic text-[var(--color-text-secondary)]">
              {t('DETAIL.NO_CREDENTIALS')}
            </span>
          )}
        </div>
      );
    },
    [t]
  );

  const grid = useDataGrid<Integration>({
    gridId: 'integrations.list',
    columns,
    getRowId: (r) => r.integrationId,
    data: integrations,
    isLoading,
    features,
    renderExpandedRow: renderCredentials,
    onRowClick: onSelect,
    stateRenderers: { empty: emptyState, loading: loadingState },
    'aria-label': t('TABLE.ARIA_LABEL'),
  });

  // Error state — the grid has no error renderer, so handle it here.
  if (error) {
    return <div className="py-12 text-center text-danger">{t('ERRORS.LOAD_FAILED')}</div>;
  }

  return <DataGrid controller={grid} />;
}
