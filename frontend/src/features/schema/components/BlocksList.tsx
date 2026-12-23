/**
 * The Block catalog grid.
 *
 * Rows navigate to the block detail, which is where the majors and their rollout live — the
 * list deliberately shows only `latestMajor`, because the lifecycle of five majors does not
 * fit a row and summarising it here would mean summarising it wrongly.
 */

import { useEffect, useMemo, useState } from 'react';
import { AlertCircle, Boxes } from 'lucide-react';
import { useNavigate } from '@tanstack/react-router';
import type { SortingState } from '@tanstack/react-table';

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

import { toSortParam, useSchemaBlocksInfinite } from '../api';
import { BLOCK_SCOPES } from '../domain';
import type { BlockPlane, BlockScope, SchemaBlock } from '../types';
import { buildBlockColumns } from './blocks-columns';

const BLOCK_ROW_ESTIMATE = 52;

interface BlocksListProps {
  onLoadedChange?: (state: { loaded: number; hasMore: boolean }) => void;
}

export function BlocksList({ onLoadedChange }: BlocksListProps) {
  const { t } = useI18n(['schema', 'common']);
  const navigate = useNavigate();

  const [search, setSearch] = useState('');
  const [planeFilter, setPlaneFilter] = useState<string[]>([]);
  const [scopeFilter, setScopeFilter] = useState<string[]>([]);
  const [sorting, setSorting] = useState<SortingState>([]);
  const debouncedSearch = useDebouncedValue(search);

  const columns = useMemo(() => buildBlockColumns(t), [t]);
  const features = useMemo(() => ({ columnVisibility: true }), []);

  // Search, plane and sort are all SERVER parameters (`search`, `plane=asset,segment`,
  // `sort=-namespace`), so the grid shows the catalog narrowed and ordered — not the pages
  // that happened to be loaded.
  const query = useSchemaBlocksInfinite({
    search: debouncedSearch,
    plane: planeFilter as BlockPlane[],
    scope: scopeFilter as BlockScope[],
    sort: toSortParam(serverSortParams(sorting, columns)),
  });
  const server = useInfiniteListAdapter<SchemaBlock>(query);

  const loaded = server.rows.length;
  const hasMore = Boolean(query.hasNextPage);
  useEffect(() => {
    onLoadedChange?.({ loaded, hasMore });
  }, [loaded, hasMore, onLoadedChange]);

  const needle = debouncedSearch.trim().toLowerCase();

  const planeOptions = useMemo(
    () => [
      { value: 'asset', label: t('BLOCKS.PLANE_ASSET') },
      { value: 'segment', label: t('BLOCKS.PLANE_SEGMENT') },
    ],
    [t]
  );

  const openBlock = useMemo(
    () => (block: SchemaBlock) => {
      navigate({
        to: '/metadata/schema/blocks/$blockId' as string,
        params: { blockId: block.blockId } as Record<string, string>,
      });
    },
    [navigate]
  );

  const rowActions = useMemo<RowAction<SchemaBlock>[]>(
    () => [
      {
        id: 'open',
        label: t('BLOCKS.OPEN_DETAIL'),
        onAction: openBlock,
      },
    ],
    [t, openBlock]
  );

  const stateRenderers = useMemo(
    () => ({
      empty: (
        <div className="py-12 text-center">
          <Boxes className="mx-auto mb-3 h-12 w-12 text-text-secondary opacity-50" />
          <p className="text-text-secondary">
            {needle || planeFilter.length > 0 || scopeFilter.length > 0
              ? t('BLOCKS.NO_MATCHES')
              : t('BLOCKS.NO_BLOCKS')}
          </p>
        </div>
      ),
      error: ({ retry }: { error: unknown; retry?: () => void }) => (
        <div className="flex flex-col items-center justify-center px-4 py-12">
          <div className="mb-3 flex h-12 w-12 items-center justify-center rounded-full bg-danger/10">
            <AlertCircle className="h-6 w-6 text-danger" />
          </div>
          <p className="mb-3 text-text-secondary">{t('BLOCKS.LOAD_ERROR')}</p>
          {retry && (
            <Button variant="secondary" size="sm" onPress={() => retry()}>
              {t('common:ACTIONS.RETRY')}
            </Button>
          )}
        </div>
      ),
    }),
    [t, needle, planeFilter.length, scopeFilter.length]
  );

  const grid = useDataGrid<SchemaBlock>({
    gridId: 'schema.blocks',
    columns,
    getRowId: (block) => block.blockId,
    server,
    onSortingChange: setSorting,
    initialSorting: sorting,
    rowActions,
    rowActionsVariant: 'menu',
    features,
    stateRenderers,
    onRowClick: openBlock,
    persistViewState: true,
    virtualizationThreshold: 0,
    infiniteScroll: true,
    rowEstimate: BLOCK_ROW_ESTIMATE,
    'aria-label': t('BLOCKS.ARIA_LABEL'),
  });

  return (
    <div className="space-y-4">
      <DataGridToolbar controller={grid}>
        <FilterBar>
          <FilterField label={t('BLOCKS.FILTERS.SEARCH_LABEL')} width="grow">
            <Input
              aria-label={t('BLOCKS.FILTERS.SEARCH_LABEL')}
              placeholder={t('BLOCKS.FILTERS.SEARCH_PLACEHOLDER')}
              value={search}
              onChange={(value) => setSearch(value)}
            />
          </FilterField>
          <FilterField label={t('BLOCKS.FILTERS.PLANE_LABEL')}>
            <FilterMultiSelect
              presentation="field"
              label={t('BLOCKS.FILTERS.PLANE_LABEL')}
              emptyValueLabel={t('BLOCKS.FILTERS.ALL_PLANES')}
              options={planeOptions}
              value={planeFilter}
              onChange={setPlaneFilter}
            />
          </FilterField>
          <FilterField label={t('BLOCKS.FILTERS.SCOPE_LABEL')}>
            <FilterMultiSelect
              presentation="field"
              label={t('BLOCKS.FILTERS.SCOPE_LABEL')}
              emptyValueLabel={t('BLOCKS.FILTERS.ALL_SCOPES')}
              options={BLOCK_SCOPES.map((scope) => ({
                value: scope,
                label: t(`BLOCKS.SCOPE_${scope.toUpperCase()}`),
              }))}
              value={scopeFilter}
              onChange={setScopeFilter}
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
