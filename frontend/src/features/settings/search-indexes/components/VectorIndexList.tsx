/**
 * VectorIndexList
 *
 * The vector index registry on the shared data-grid, alongside `IndexList`.
 *
 * WHY THIS EXISTS: the registry has always carried the metadata that makes an
 * index legible — a human name, a description, what the source media is, which
 * aspect of it was embedded, how wide the vectors are and which store holds them —
 * and it is seeded at deploy time from the same declarations the provisioner
 * builds the physical indexes from. None of it was reachable from the UI: the
 * Indexes page listed only the three lexical projections, so nine described,
 * queryable vector spaces existed and were invisible.
 *
 * READ-ONLY, deliberately, and it is not an oversight to explain later. Every row
 * is `provisioningMode: 'system'`, and a vector index's identity IS its geometry
 * plus its (modality, representation, granularity) triple — that is precisely why
 * a query vector from one may not be matched against another. Editing any of it
 * would mean re-embedding the corpus, so the sanctioned change is to mint a
 * revision and repoint the route, which is a deployment. No row click, no detail
 * panel, no actions column: there is nothing here to act on, and offering a
 * control that cannot work is worse than offering none.
 *
 * Columns live in `vector-index-columns`.
 */

import { useCallback, useMemo } from 'react';
import { useI18n } from '@/i18n';
import { DataGrid, useDataGrid } from '@/shared/components/ui/data-grid';
import { useVectorIndexes } from '../api';
import type { VectorIndex } from '../types';
import { buildVectorIndexColumns } from './vector-index-columns';

export function VectorIndexList() {
  const { t } = useI18n(['settings', 'common']);
  const { data, isLoading, error, refetch } = useVectorIndexes();

  const indexes = useMemo<VectorIndex[]>(() => {
    if (!data) return [];
    const items = Array.isArray(data) ? data : (data as { items?: VectorIndex[] }).items;
    return items ?? [];
  }, [data]);

  const columns = useMemo(() => buildVectorIndexColumns(t), [t]);

  const handleRetry = useCallback(() => {
    void refetch();
  }, [refetch]);

  const grid = useDataGrid<VectorIndex>({
    gridId: 'settings.vectorIndexes',
    columns,
    getRowId: (row) => row.indexId,
    data: indexes,
    isLoading,
    error,
    onRetry: handleRetry,
    features: { globalFilter: true },
    'aria-label': t('INDEXES.VECTOR.TITLE'),
  });

  return <DataGrid controller={grid} />;
}
