/**
 * IndexList
 *
 * Search indexes listing on the shared data-grid
 * (`@/shared/components/ui/data-grid`), matching Teams, Permission Sets, Nodes
 * and the schema pages.
 *
 * It used to be a hand-rolled stack of `Surface` cards with its own loading,
 * error and empty branches. All three are grid features now (`isLoading`,
 * `error`, `onRetry`), so the bespoke versions are gone rather than reimplemented
 * — that is the whole point of moving: one place decides what an empty table or a
 * failed fetch looks like.
 *
 * Columns live in `index-columns`.
 *
 * ONE THING THE GRID DOES NOT CARRY OVER: the card list drew a ring around the
 * selected row. The shared grid's selection model is checkbox/bulk-action
 * selection, not "the row whose detail panel is open", so there is no standard
 * way to express it. Row click still opens the panel; the panel itself shows
 * which index it is about.
 */

import { useCallback, useMemo } from 'react';
import { useI18n } from '@/i18n';
import { DataGrid, useDataGrid } from '@/shared/components/ui/data-grid';
import { useSearchIndexes } from '../api';
import type { SearchIndex } from '../types';
import { buildIndexColumns } from './index-columns';

export interface IndexListProps {
  /**
   * Callback when an index row is activated.
   *
   * There is deliberately no `selectedIndexId`. The card list used it to ring the
   * selected card; the shared grid has no standard way to mark "the row whose
   * detail panel is open" (`RowRuntimeState` covers pending/saving/error only),
   * so carrying the prop would advertise an effect it cannot have.
   */
  onSelectIndex: (indexId: string) => void;
}

export function IndexList({ onSelectIndex }: IndexListProps) {
  const { t } = useI18n(['settings', 'common']);
  const { data, isLoading, error, refetch } = useSearchIndexes();

  const indexes = useMemo<SearchIndex[]>(() => {
    if (!data) return [];
    // The hook returns either a paginated envelope or a bare array depending on
    // the caller; normalise both rather than assuming one.
    const items = Array.isArray(data) ? data : (data as { items?: SearchIndex[] }).items;
    return items ?? [];
  }, [data]);

  const columns = useMemo(() => buildIndexColumns(t), [t]);

  const handleRowClick = useCallback(
    (index: SearchIndex) => onSelectIndex(index.indexId),
    [onSelectIndex]
  );

  const handleRetry = useCallback(() => {
    void refetch();
  }, [refetch]);

  const grid = useDataGrid<SearchIndex>({
    gridId: 'settings.searchIndexes',
    columns,
    getRowId: (row) => row.indexId,
    data: indexes,
    isLoading,
    error,
    onRetry: handleRetry,
    features: { globalFilter: true },
    onRowClick: handleRowClick,
    'aria-label': t('INDEXES.TITLE'),
  });

  return <DataGrid controller={grid} />;
}
