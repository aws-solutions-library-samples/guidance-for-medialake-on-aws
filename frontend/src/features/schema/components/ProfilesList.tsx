/**
 * The Profile list. Rows open the detail, which is where mounts are managed.
 */

import { useEffect, useMemo, useState } from 'react';
import { AlertCircle, Layers3 } from 'lucide-react';
import { useNavigate } from '@tanstack/react-router';
import type { SortingState } from '@tanstack/react-table';

import { useI18n } from '@/i18n';
import { useDebouncedValue } from '@/hooks/useDebouncedValue';
import { FilterBar, FilterField } from '@/shared/components/filters';
import { Button, Input, Surface } from '@/shared/components/ui/primitives';
import {
  DataGrid,
  DataGridToolbar,
  useDataGrid,
  serverSortParams,
  useInfiniteListAdapter,
  type RowAction,
} from '@/shared/components/ui/data-grid';

import { toSortParam, useSchemaProfilesInfinite } from '../api';
import type { SchemaProfile } from '../types';
import { buildProfileColumns } from './profiles-columns';

const PROFILE_ROW_ESTIMATE = 52;

/**
 * The id ships hidden (the name cell already shows it); reinstating it from the column
 * manager is how a reader sorts by it. Module-level so its identity is stable.
 */
const INITIAL_COLUMN_VISIBILITY = { profileId: false };

interface ProfilesListProps {
  onLoadedChange?: (state: { loaded: number; hasMore: boolean }) => void;
}

export function ProfilesList({ onLoadedChange }: ProfilesListProps) {
  const { t } = useI18n(['schema', 'common']);
  const navigate = useNavigate();

  const [search, setSearch] = useState('');
  const [sorting, setSorting] = useState<SortingState>([]);
  const debouncedSearch = useDebouncedValue(search);

  const columns = useMemo(() => buildProfileColumns(t), [t]);
  const features = useMemo(() => ({ columnVisibility: true }), []);

  // SERVER-side: `search` matches display name, profile id and axis value
  // (case-insensitive substring), and `sort` orders the whole catalog.
  const query = useSchemaProfilesInfinite({
    search: debouncedSearch,
    sort: toSortParam(serverSortParams(sorting, columns)),
  });
  const server = useInfiniteListAdapter<SchemaProfile>(query);

  const loaded = server.rows.length;
  const hasMore = Boolean(query.hasNextPage);
  useEffect(() => {
    onLoadedChange?.({ loaded, hasMore });
  }, [loaded, hasMore, onLoadedChange]);

  const needle = debouncedSearch.trim().toLowerCase();

  const openProfile = useMemo(
    () => (profile: SchemaProfile) => {
      navigate({
        to: '/metadata/schema/profiles/$profileId' as string,
        params: { profileId: profile.profileId } as Record<string, string>,
      });
    },
    [navigate]
  );

  const rowActions = useMemo<RowAction<SchemaProfile>[]>(
    () => [{ id: 'open', label: t('PROFILES.OPEN_DETAIL'), onAction: openProfile }],
    [t, openProfile]
  );

  const stateRenderers = useMemo(
    () => ({
      empty: (
        <div className="py-12 text-center">
          <Layers3 className="mx-auto mb-3 h-12 w-12 text-text-secondary opacity-50" />
          <p className="text-text-secondary">
            {needle ? t('PROFILES.NO_MATCHES') : t('PROFILES.NO_PROFILES')}
          </p>
        </div>
      ),
      error: ({ retry }: { error: unknown; retry?: () => void }) => (
        <div className="flex flex-col items-center justify-center px-4 py-12">
          <div className="mb-3 flex h-12 w-12 items-center justify-center rounded-full bg-danger/10">
            <AlertCircle className="h-6 w-6 text-danger" />
          </div>
          <p className="mb-3 text-text-secondary">{t('PROFILES.LOAD_ERROR')}</p>
          {retry && (
            <Button variant="secondary" size="sm" onPress={() => retry()}>
              {t('common:ACTIONS.RETRY')}
            </Button>
          )}
        </div>
      ),
    }),
    [t, needle]
  );

  const grid = useDataGrid<SchemaProfile>({
    gridId: 'schema.profiles',
    columns,
    getRowId: (profile) => profile.profileId,
    server,
    onSortingChange: setSorting,
    initialSorting: sorting,
    initialColumnVisibility: INITIAL_COLUMN_VISIBILITY,
    rowActions,
    rowActionsVariant: 'menu',
    features,
    stateRenderers,
    onRowClick: openProfile,
    persistViewState: true,
    virtualizationThreshold: 0,
    infiniteScroll: true,
    rowEstimate: PROFILE_ROW_ESTIMATE,
    'aria-label': t('PROFILES.ARIA_LABEL'),
  });

  return (
    <div className="space-y-4">
      <DataGridToolbar controller={grid}>
        <FilterBar>
          <FilterField label={t('PROFILES.FILTERS.SEARCH_LABEL')} width="grow">
            <Input
              aria-label={t('PROFILES.FILTERS.SEARCH_LABEL')}
              placeholder={t('PROFILES.FILTERS.SEARCH_PLACEHOLDER')}
              value={search}
              onChange={(value) => setSearch(value)}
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
