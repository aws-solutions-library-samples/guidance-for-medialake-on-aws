/**
 * The Field catalog grid.
 *
 * Search is SERVER-side, via `GET /schemas/fields?search=`. An earlier version filtered the
 * loaded rows client-side on the belief that no such parameter existed — the search was for a
 * `q` param, and the one the route actually reads is named `search`. That was not a harmless
 * difference: with a 50-row page over 66 fields, searching for a field id on the second page
 * returned NOTHING while the record existed and the API would have found it.
 *
 * The server matches the display name and the field id, and deliberately NOT the description
 * — a description hit would return fields whose name has nothing to do with the query, which
 * reads as a broken search rather than a broad one. That decision belongs to the route, so
 * this grid does not re-implement it.
 */

import { useEffect, useMemo, useState } from 'react';
import type { SortingState } from '@tanstack/react-table';
import { AlertCircle, Layers } from 'lucide-react';

import { useI18n } from '@/i18n';
import { useDebouncedValue } from '@/hooks/useDebouncedValue';
import { FilterBar, FilterField, FilterMultiSelect } from '@/shared/components/filters';
import { Button, Input, Surface } from '@/shared/components/ui/primitives';
import {
  DataGrid,
  DataGridToolbar,
  useDataGrid,
  serverSortParams,
  useInfiniteListAdapter,
  type RowAction,
} from '@/shared/components/ui/data-grid';

import { toSortParam, useSchemaFieldsInfinite } from '../api';
import { FIELD_TYPES, type SchemaField } from '../types';
import { buildFieldColumns } from './fields-columns';

/** A single-line name cell — the id moved to its own hidden-by-default column. */
const FIELD_ROW_ESTIMATE = 44;

interface FieldsListProps {
  onLoadedChange?: (state: { loaded: number; hasMore: boolean }) => void;
  /** Open a field's detail (where it is used, its display text, delete). */
  onOpen?: (field: SchemaField) => void;
}

export function FieldsList({ onLoadedChange, onOpen }: FieldsListProps) {
  const { t } = useI18n(['schema', 'common']);
  const [search, setSearch] = useState('');
  const [typeFilter, setTypeFilter] = useState<string[]>([]);
  const [sorting, setSorting] = useState<SortingState>([]);
  const debouncedSearch = useDebouncedValue(search);

  const columns = useMemo(() => buildFieldColumns(t), [t]);
  const features = useMemo(() => ({ columnVisibility: true }), []);

  // `type` and `sort` are server parameters like `search`, so a type-narrowed or reordered
  // grid is the whole catalog narrowed or reordered.
  const query = useSchemaFieldsInfinite({
    search: debouncedSearch,
    type: typeFilter,
    sort: toSortParam(serverSortParams(sorting, columns)),
  });
  const server = useInfiniteListAdapter<SchemaField>(query);

  const loaded = server.rows.length;
  const hasMore = Boolean(query.hasNextPage);
  useEffect(() => {
    onLoadedChange?.({ loaded, hasMore });
  }, [loaded, hasMore, onLoadedChange]);

  const needle = debouncedSearch.trim().toLowerCase();
  const isFiltered = Boolean(needle) || typeFilter.length > 0;

  // Type names are the wire vocabulary (`timecode`, `boundingBox`) and are shown as such in
  // the grid's type column, so the filter offers the same strings.
  const typeOptions = FIELD_TYPES.map((type) => ({ value: type, label: type }));

  // Both ship HIDDEN and both are reinstatable from the column manager, which
  // `persistViewState` then remembers. The id is 315px of uuid that is copied rather than
  // scanned; the description is empty for all 66 platform fields because the catalog carries
  // none. Declared as columns rather than omitted so neither is unreachable — and because
  // the grid spreads these defaults over the persisted state, a reader who had already
  // opened this grid still gets them hidden rather than inheriting a stale visible set.
  const initialColumnVisibility = useMemo(() => ({ fieldId: false, description: false }), []);

  const stateRenderers = useMemo(
    () => ({
      empty: (
        <div className="py-12 text-center">
          <Layers className="mx-auto mb-3 h-12 w-12 text-text-secondary opacity-50" />
          <p className="text-text-secondary">
            {isFiltered ? t('FIELDS.NO_MATCHES') : t('FIELDS.NO_FIELDS')}
          </p>
        </div>
      ),
      error: ({ retry }: { error: unknown; retry?: () => void }) => (
        <div className="flex flex-col items-center justify-center px-4 py-12">
          <div className="mb-3 flex h-12 w-12 items-center justify-center rounded-full bg-danger/10">
            <AlertCircle className="h-6 w-6 text-danger" />
          </div>
          <p className="mb-3 text-text-secondary">{t('FIELDS.LOAD_ERROR')}</p>
          {retry && (
            <Button variant="secondary" size="sm" onPress={() => retry()}>
              {t('common:ACTIONS.RETRY')}
            </Button>
          )}
        </div>
      ),
    }),
    [t, isFiltered]
  );

  const rowActions = useMemo<RowAction<SchemaField>[]>(
    () => (onOpen ? [{ id: 'open', label: t('FIELDS.OPEN_DETAIL'), onAction: onOpen }] : []),
    [t, onOpen]
  );

  const grid = useDataGrid<SchemaField>({
    gridId: 'schema.fields',
    columns,
    getRowId: (field) => field.fieldId,
    server,
    rowActions,
    rowActionsVariant: 'menu',
    onRowClick: onOpen,
    onSortingChange: setSorting,
    initialSorting: sorting,
    features,
    initialColumnVisibility,
    stateRenderers,
    persistViewState: true,
    // Virtualized from the first row rather than after a threshold: switching scroll
    // containers mid-session moves the list under the reader.
    virtualizationThreshold: 0,
    infiniteScroll: true,
    rowEstimate: FIELD_ROW_ESTIMATE,
    'aria-label': t('FIELDS.ARIA_LABEL'),
  });

  return (
    <div className="space-y-4">
      <DataGridToolbar controller={grid}>
        <FilterBar>
          <FilterField label={t('FIELDS.FILTERS.SEARCH_LABEL')} width="grow">
            <Input
              aria-label={t('FIELDS.FILTERS.SEARCH_LABEL')}
              placeholder={t('FIELDS.FILTERS.SEARCH_PLACEHOLDER')}
              value={search}
              onChange={(value) => setSearch(value)}
            />
          </FilterField>
          <FilterField label={t('FIELDS.FILTERS.TYPE_LABEL')}>
            <FilterMultiSelect
              presentation="field"
              label={t('FIELDS.FILTERS.TYPE_LABEL')}
              emptyValueLabel={t('FIELDS.FILTERS.ALL_TYPES')}
              options={typeOptions}
              value={typeFilter}
              onChange={setTypeFilter}
            />
          </FilterField>
        </FilterBar>
      </DataGridToolbar>

      <Surface variant="card">
        <div style={{ ['--dg-virtual-max-height' as string]: 'min(72vh, 64rem)' }}>
          <DataGrid controller={grid} showToolbar={false} />
        </div>
      </Surface>
    </div>
  );
}
