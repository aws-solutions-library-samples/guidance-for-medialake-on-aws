/**
 * PresetManagementPage — the node-preset library.
 *
 * Rebuilt on the shared DataGrid. What that buys, beyond looking
 * like every other management surface:
 *
 * - **Real server filtering.** Search, origin, node and tag filters are query
 *   params, not a client-side `.filter()` over the loaded page. The previous page
 *   searched only what pagination happened to have fetched, so a preset on page 3
 *   was invisible to a search that should have found it.
 * - **Real pagination.** `useInfiniteQuery` + the grid's infinite scroll, instead
 *   of a `cursor` state that REPLACED the page rather than appending to it (so
 *   "Load more" lost the rows above it).
 * - **Filter axes from the server.** The origin/node/tag options come from
 *   `/nodes/presets/facets`, computed over the same visibility predicate as the
 *   list, so the offered values are the real value space rather than whatever is
 *   on screen.
 * - **One mutation path.** Row actions call the preset hooks (which invalidate the
 *   cache and surface errors) instead of hand-rolled `useMutation` + raw `api.*`.
 *
 * Origin rules mirror the API; the scope/CASL mirror here is UX only and the API
 * remains the enforcement point:
 * - `tenant` presets: edit (revision bump; 409 → reload prompt), delete/restore.
 * - `system`/`platform`: any caller may copy to a tenant preset; platform admins
 *   may publish new platform versions and deprecate.
 */

import { useCallback, useEffect, useMemo, useState } from 'react';
import { useNavigate, useSearch } from '@tanstack/react-router';
import {
  ArrowUpCircle,
  CalendarClock,
  Copy,
  Layers,
  Pencil,
  Plus,
  RotateCcw,
  Trash2,
  Upload,
  XCircle,
} from 'lucide-react';
import { Dialog, Surface, Input, Button, toast } from '@/shared/components/ui/primitives';
import {
  DataGrid,
  DataGridToolbar,
  useDataGrid,
  useInfiniteListAdapter,
  serverSortParams,
  parseSorting,
  serializeSorting,
} from '@/shared/components/ui/data-grid';
import {
  AppliedFilterChips,
  FilterBar,
  FilterField,
  FilterMultiSelect,
  type AppliedFilterChip,
} from '@/shared/components/filters';
import type { SortingState } from '@tanstack/react-table';
import { useI18n } from '@/i18n';
import { logger } from '@/utils/logger';
import { usePermission } from '@/authorization';
import { useDebouncedValue } from '@/hooks/useDebouncedValue';
import { ApiError } from '@/shared/api';
import {
  usePresetFacets,
  usePresetLibraryInfinite,
  presetLibraryIsDegraded,
  useDeletePreset,
  useRestorePreset,
  useUpdatePreset,
} from '@/features/workflow-canvas/api/presetHooks';
import type {
  NodePreset,
  PresetOrigin,
  PresetScope,
} from '@/features/workflow-canvas/api/presetTypes';
import { buildPresetColumns, PRESET_ROW_ESTIMATE, presetRowId } from './preset-columns';
import { PresetDetail } from './PresetDetail';
import { PresetCreateDialog } from './PresetCreateDialog';
import { PresetCopyDialog } from './PresetCopyDialog';
import { PresetEditDialog } from './PresetEditDialog';
import { PresetPublishDialog } from './PresetPublishDialog';
import { PresetSunsetDialog } from './PresetSunsetDialog';
import { PresetUpgradeDialog } from './PresetUpgradeDialog';
import { PresetDeleteDialog } from './PresetDeleteDialog';

/**
 * The two LIBRARIES a reader can include. The server's `scope` is still one of
 * `mine | shared | all`; the control is a multi-select over these two and `all` is
 * simply both ticked — there is no third "mine and shared" option to explain.
 */
const LIBRARIES = ['mine', 'shared'] as const;
type Library = (typeof LIBRARIES)[number];

/** Libraries the reader has ticked → the one `scope` the API understands. */
function scopeForLibraries(libraries: readonly Library[]): PresetScope {
  const mine = libraries.includes('mine');
  const shared = libraries.includes('shared');
  if (mine && !shared) return 'mine';
  if (shared && !mine) return 'shared';
  // Both, or neither: an empty selection on a filter means "do not filter", and the
  // unfiltered library is everything the reader may see.
  return 'all';
}

/** Default sort — matches the server default so the header indicator is honest. */
const DEFAULT_SORTING: SortingState = [{ id: 'name', desc: false }];

/** A page big enough that the first screen rarely needs a second request. */
const PAGE_SIZE = 100;

export function PresetManagementPage() {
  const { t } = useI18n(['workflows', 'common']);
  const { hasScope } = usePermission();
  // Scope mirror for UX only — the API is the enforcement point.
  const isPlatformAdmin =
    hasScope('platform.nodes:manage') || hasScope('platform.nodes:*') || hasScope('platform:*');

  // The provenance chip on a pipeline node links here with `?nodeId=&presetId=`, so
  // the drawer must open on that preset. Read once as the INITIAL selection: this is
  // a deep-link entry point, not a controlled binding — re-deriving it on every
  // search change would reopen the drawer the moment the sort param is written.
  const navigate = useNavigate();
  const {
    nodeId: linkedNodeId,
    presetId: linkedPresetId,
    sort: initialSort,
  } = useSearch({ strict: false }) as {
    nodeId?: string;
    presetId?: string;
    sort?: string;
  };

  // ---- filter state (consumer-owned, matching every other server-mode grid) ----
  const [search, setSearch] = useState('');
  // Default to the reader's own library — the same default the API applies.
  const [libraries, setLibraries] = useState<Library[]>(['mine']);
  const scope = scopeForLibraries(libraries);
  const [originFilter, setOriginFilter] = useState<PresetOrigin[]>([]);
  const [nodeFilter, setNodeFilter] = useState<string[]>(linkedNodeId ? [linkedNodeId] : []);
  const [tagFilter, setTagFilter] = useState<string[]>([]);
  const [showDeprecated, setShowDeprecated] = useState(false);
  const [sorting, setSorting] = useState<SortingState>(() => {
    const fromUrl = parseSorting(initialSort);
    return fromUrl.length > 0 ? fromUrl : DEFAULT_SORTING;
  });

  // Dialog + drawer state.
  const [editing, setEditing] = useState<NodePreset | null>(null);
  const [publishing, setPublishing] = useState<NodePreset | null>(null);
  const [deleting, setDeleting] = useState<NodePreset | null>(null);
  const [copying, setCopying] = useState<NodePreset | null>(null);
  const [sunsetting, setSunsetting] = useState<NodePreset | null>(null);
  const [upgrading, setUpgrading] = useState<NodePreset | null>(null);
  const [creating, setCreating] = useState(false);
  const [openPreset, setOpenPreset] = useState<{ nodeId: string; presetId: string } | null>(
    linkedNodeId && linkedPresetId ? { nodeId: linkedNodeId, presetId: linkedPresetId } : null
  );

  const columns = useMemo(() => buildPresetColumns(t), [t]);

  // Debounced so a typist does not fire a request per keystroke. Delay comes from
  // deployment config (`ui.debounceMs`) — never hardcoded per input.
  const debouncedSearch = useDebouncedValue(search);

  const sortSelection = useMemo(() => serverSortParams(sorting, columns), [sorting, columns]);

  const filters = useMemo(
    () => ({
      scope,
      search: debouncedSearch.trim() || undefined,
      origin: originFilter.length ? originFilter : undefined,
      nodeId: nodeFilter.length ? nodeFilter : undefined,
      tags: tagFilter.length ? tagFilter : undefined,
      includeDeprecated: showDeprecated || undefined,
      sortBy: sortSelection?.field as
        | 'name'
        | 'updated_at'
        | 'created_at'
        | 'origin'
        | 'node_id'
        | 'revision'
        | undefined,
      sortOrder: sortSelection?.order,
    }),
    [
      scope,
      debouncedSearch,
      originFilter,
      nodeFilter,
      tagFilter,
      showDeprecated,
      sortSelection?.field,
      sortSelection?.order,
    ]
  );

  const libraryQuery = usePresetLibraryInfinite(filters, { pageSize: PAGE_SIZE });
  const server = useInfiniteListAdapter<NodePreset>(libraryQuery);
  const facetsQuery = usePresetFacets(scope);

  // The fallback list is unsorted, unsearched and (for `scope=all`) narrower than
  // asked for. Saying so is the point: a search outage must not read as "these are
  // all your presets".
  const isDegraded = presetLibraryIsDegraded(libraryQuery.data);

  // ---- mutations (hooks, not hand-rolled — each row carries its own nodeId) ----
  const updatePreset = useUpdatePreset();
  const deletePreset = useDeletePreset();
  const restorePreset = useRestorePreset();

  const reportError = useCallback(
    (scopeLabel: string, error: unknown) => {
      logger.warn(`[PresetManagementPage] ${scopeLabel} failed`, { error });
      toast.error(
        ApiError.isApiError(error) ? error.message : t('PRESETS.MANAGEMENT.ERROR_GENERIC')
      );
    },
    [t]
  );

  const setDeprecated = useCallback(
    (preset: NodePreset, deprecated: boolean) => {
      updatePreset.mutate(
        {
          nodeId: preset.nodeId,
          presetId: preset.presetId,
          data: {
            deprecated,
            // Only meaningful on the mutable tenant path; the shared planes route
            // deprecation straight through and ignore it. Sending it there would be
            // harmless but misleading, so it is scoped to where it is enforced.
            ...(preset.origin === 'tenant' ? { expectedRevision: preset.revision } : {}),
          },
        },
        {
          onSuccess: () =>
            toast.success(
              deprecated
                ? t('PRESETS.MANAGEMENT.DEPRECATE_SUCCESS')
                : t('PRESETS.MANAGEMENT.UNDEPRECATE_SUCCESS')
            ),
          onError: (error) => reportError('Deprecate', error),
        }
      );
    },
    [updatePreset, reportError, t]
  );

  const handleCopy = useCallback((preset: NodePreset) => {
    // Opens the rename dialog rather than copying immediately: the copy exists to
    // diverge from its source, and an unnamed copy is indistinguishable from it in
    // the very list the user looks at next.
    setCopying(preset);
  }, []);

  const handleRestore = useCallback(
    (preset: NodePreset) => {
      restorePreset.mutate(
        { nodeId: preset.nodeId, presetId: preset.presetId },
        {
          onSuccess: () => toast.success(t('PRESETS.MANAGEMENT.RESTORE_SUCCESS')),
          onError: (error) => reportError('Restore', error),
        }
      );
    },
    [restorePreset, reportError, t]
  );

  const handleDeleteConfirmed = useCallback(() => {
    if (!deleting) return;
    deletePreset.mutate(
      { nodeId: deleting.nodeId, presetId: deleting.presetId },
      {
        onSuccess: () => {
          toast.success(t('PRESETS.MANAGEMENT.DELETE_SUCCESS'));
          setDeleting(null);
        },
        onError: (error) => reportError('Delete', error),
      }
    );
  }, [deleting, deletePreset, reportError, t]);

  // ---- grid wiring ----
  const rowActions = useMemo(
    () => [
      {
        id: 'edit',
        label: t('PRESETS.MANAGEMENT.ACTION_EDIT'),
        icon: <Pencil size={15} aria-hidden="true" />,
        isHidden: (row: NodePreset) => row.origin !== 'tenant',
        onAction: (row: NodePreset) => setEditing(row),
      },
      {
        id: 'copy',
        label: t('PRESETS.MANAGEMENT.ACTION_COPY'),
        icon: <Copy size={15} aria-hidden="true" />,
        // Copy-to-tenant only makes sense from a shared plane; copying your own
        // preset is a different feature (duplicate) the API does not offer here.
        isHidden: (row: NodePreset) => row.origin === 'tenant',
        onAction: handleCopy,
      },
      {
        id: 'publish',
        label: t('PRESETS.MANAGEMENT.ACTION_PUBLISH'),
        icon: <Upload size={15} aria-hidden="true" />,
        isHidden: (row: NodePreset) => row.origin !== 'platform' || !isPlatformAdmin,
        onAction: (row: NodePreset) => setPublishing(row),
      },
      {
        id: 'upgrade',
        label: t('PRESETS.UPGRADE.ACTION'),
        icon: <ArrowUpCircle size={15} aria-hidden="true" />,
        // Offered on every plane, to anyone: re-pointing instances at the current
        // preset is a pipeline EDIT, and the pipelines API authorizes each PATCH
        // individually — a caller without edit rights on a given pipeline sees that
        // pipeline's row fail rather than being denied the whole operation.
        onAction: (row: NodePreset) => setUpgrading(row),
      },
      {
        id: 'sunset',
        label: t('PRESETS.MANAGEMENT.ACTION_SUNSET'),
        icon: <CalendarClock size={15} aria-hidden="true" />,
        // Shared planes only, platform admins only — the API refuses a sunset on a
        // tenant preset outright (400 PRESET_015), so offering it there would be an
        // affordance that cannot succeed.
        isHidden: (row: NodePreset) => row.origin === 'tenant' || !isPlatformAdmin,
        onAction: (row: NodePreset) => setSunsetting(row),
      },
      {
        id: 'deprecate',
        label: t('PRESETS.MANAGEMENT.ACTION_DEPRECATE'),
        icon: <XCircle size={15} aria-hidden="true" />,
        // Deprecating a shared preset is platform governance; deprecating your own
        // tenant preset is not, so the tenant plane needs no admin scope.
        isHidden: (row: NodePreset) =>
          row.deprecated || (row.origin !== 'tenant' && !isPlatformAdmin),
        onAction: (row: NodePreset) => setDeprecated(row, true),
      },
      {
        id: 'undeprecate',
        label: t('PRESETS.MANAGEMENT.ACTION_UNDEPRECATE'),
        icon: <RotateCcw size={15} aria-hidden="true" />,
        isHidden: (row: NodePreset) =>
          !row.deprecated || (row.origin !== 'tenant' && !isPlatformAdmin),
        onAction: (row: NodePreset) => setDeprecated(row, false),
      },
      {
        id: 'restore',
        label: t('PRESETS.MANAGEMENT.ACTION_RESTORE'),
        icon: <RotateCcw size={15} aria-hidden="true" />,
        // Tombstones never appear in a list read, so this is only reachable on a
        // row hydrated from a deep link. Kept because the action exists and hiding
        // it would leave no way back from a delete.
        isHidden: (row: NodePreset) => !row.deleted,
        onAction: handleRestore,
      },
      {
        id: 'delete',
        label: t('PRESETS.MANAGEMENT.ACTION_DELETE'),
        icon: <Trash2 size={15} aria-hidden="true" />,
        variant: 'danger' as const,
        isHidden: (row: NodePreset) => row.origin !== 'tenant' || Boolean(row.deleted),
        onAction: (row: NodePreset) => setDeleting(row),
      },
    ],
    [t, isPlatformAdmin, handleCopy, handleRestore, setDeprecated]
  );

  const rowsById = useMemo(() => {
    const map = new Map<string, NodePreset>();
    for (const row of server.rows) map.set(presetRowId(row), row);
    return map;
  }, [server.rows]);

  const handleRowClick = useCallback((row: NodePreset) => {
    setOpenPreset({ nodeId: row.nodeId, presetId: row.presetId });
  }, []);

  /** The row backing the open drawer, when it is on a loaded page. */
  const openRow = openPreset
    ? rowsById.get(`${openPreset.nodeId}:${openPreset.presetId}`)
    : undefined;

  // Mirror the sort into the URL so a shared link reproduces the order. Write-only
  // and shallow-merged: `replace` keeps the back button meaningful (a sort is not a
  // navigation), and spreading the previous search preserves the deep-link params.
  useEffect(() => {
    const sort = serializeSorting(sorting);
    void navigate({
      to: '.',
      search: (prev: Record<string, unknown>) => ({ ...prev, sort }),
      replace: true,
    });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [sorting]);

  const bulkActions = useMemo(
    () => [
      {
        id: 'bulk-deprecate',
        label: t('PRESETS.MANAGEMENT.BULK_DEPRECATE'),
        icon: <XCircle size={15} aria-hidden="true" />,
        onAction: (ids: Array<string | number>) => {
          const targets = ids
            .map((id) => rowsById.get(String(id)))
            .filter((row): row is NodePreset => {
              if (!row || row.deprecated) return false;
              return row.origin === 'tenant' || isPlatformAdmin;
            });
          if (targets.length === 0) {
            // Selection can legitimately contain rows nobody may deprecate (a
            // system preset for a non-admin). Say so rather than no-op silently.
            toast.info(t('PRESETS.MANAGEMENT.BULK_NOTHING_ELIGIBLE'));
            return;
          }
          for (const target of targets) setDeprecated(target, true);
        },
      },
    ],
    [t, rowsById, isPlatformAdmin, setDeprecated]
  );

  const features = useMemo(
    () => ({ sorting: true, reordering: true, selection: 'multiple' as const }),
    []
  );

  const hasAnyFilter =
    Boolean(search) ||
    originFilter.length > 0 ||
    nodeFilter.length > 0 ||
    tagFilter.length > 0 ||
    scope !== 'mine' ||
    showDeprecated;

  const stateRenderers = useMemo(
    () => ({
      empty: (
        <div className="flex flex-col items-center gap-2 py-12 text-center">
          <Layers className="h-8 w-8 text-text-secondary" aria-hidden="true" />
          <h3 className="font-medium text-text">
            {hasAnyFilter
              ? t('PRESETS.MANAGEMENT.NO_RESULTS')
              : t('PRESETS.MANAGEMENT.EMPTY_TITLE')}
          </h3>
          {!hasAnyFilter && (
            <p className="max-w-md text-sm text-text-secondary">
              {t('PRESETS.MANAGEMENT.EMPTY_DESCRIPTION')}
            </p>
          )}
        </div>
      ),
    }),
    [t, hasAnyFilter]
  );

  const grid = useDataGrid<NodePreset>({
    gridId: 'presets.library',
    columns,
    getRowId: presetRowId,
    server,
    onSortingChange: setSorting,
    initialSorting: sorting,
    onRowClick: handleRowClick,
    rowActions,
    rowActionsVariant: 'menu',
    bulkActions,
    features,
    stateRenderers,
    // Tags and creation date are opt-in; the choice persists per user.
    initialColumnVisibility: { tags: false, createdAt: false, sunsetAt: false },
    persistViewState: true,
    // Virtualized from row 0 rather than past a threshold: the library is unbounded,
    // so a threshold would always be crossed mid-session and swap the scroll
    // container under the reader.
    virtualizationThreshold: 0,
    infiniteScroll: true,
    rowEstimate: PRESET_ROW_ESTIMATE,
    'aria-label': t('PRESETS.MANAGEMENT.TITLE'),
  });

  // Consumer-owned filters bypass the grid's own selection reset, so a selection
  // made before a filter change would silently apply to rows that are no longer
  // visible.
  useEffect(() => {
    grid.selection.clear();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [filters]);

  const facets = facetsQuery.data;
  // Facets arrive as `{value, count}` buckets, not bare strings; the count feeds the
  // option so the picker can say how many presets each value would match.
  const originOptions = useMemo(
    () =>
      facets?.origins?.length
        ? facets.origins.map(({ value, count }) => ({
            value,
            label: t(`PRESETS.ORIGIN.${value.toUpperCase()}`),
            count,
          }))
        : (['system', 'platform', 'tenant'] as const).map((origin) => ({
            value: origin,
            label: t(`PRESETS.ORIGIN.${origin.toUpperCase()}`),
          })),
    [facets?.origins, t]
  );
  const nodeOptions = useMemo(
    () => (facets?.nodes ?? []).map(({ value, count }) => ({ value, count })),
    [facets?.nodes]
  );
  const tagOptions = useMemo(
    () => (facets?.tags ?? []).map(({ value, count }) => ({ value, count })),
    [facets?.tags]
  );
  const libraryOptions = useMemo(
    () =>
      LIBRARIES.map((value) => ({
        value,
        label: t(`PRESETS.MANAGEMENT.SCOPE_${value.toUpperCase()}`),
      })),
    [t]
  );

  const clearAllFilters = useCallback(() => {
    // Full scope on purpose — a clear-all that leaves the search box populated is
    // the most common way a user concludes the filters are broken.
    setSearch('');
    setLibraries(['mine']);
    setOriginFilter([]);
    setNodeFilter([]);
    setTagFilter([]);
    setShowDeprecated(false);
  }, []);

  const appliedChips = useMemo<AppliedFilterChip[]>(() => {
    const chips: AppliedFilterChip[] = [];
    const axis = (labelKey: string, value: string, label: string, onRemove: () => void) => ({
      id: `${labelKey}:${value}`,
      label: `${t(labelKey)}: ${label}`,
      onRemove,
    });

    if (search) {
      chips.push(axis('PRESETS.MANAGEMENT.FILTER_SEARCH', search, search, () => setSearch('')));
    }
    // One chip per library beyond the default: ticking "Shared catalog" on top of
    // "My presets" reads as one added filter, not as a switch to a third mode.
    for (const library of libraries.filter((value) => value !== 'mine')) {
      chips.push(
        axis(
          'PRESETS.MANAGEMENT.FILTER_SCOPE',
          library,
          t(`PRESETS.MANAGEMENT.SCOPE_${library.toUpperCase()}`),
          () => setLibraries((prev) => prev.filter((value) => value !== library))
        )
      );
    }
    for (const origin of originFilter) {
      chips.push(
        axis(
          'PRESETS.MANAGEMENT.COLUMN_ORIGIN',
          origin,
          t(`PRESETS.ORIGIN.${origin.toUpperCase()}`),
          () => setOriginFilter((prev) => prev.filter((value) => value !== origin))
        )
      );
    }
    for (const nodeId of nodeFilter) {
      chips.push(
        axis('PRESETS.MANAGEMENT.COLUMN_NODE', nodeId, nodeId, () =>
          setNodeFilter((prev) => prev.filter((value) => value !== nodeId))
        )
      );
    }
    for (const tag of tagFilter) {
      chips.push(
        axis('PRESETS.MANAGEMENT.COLUMN_TAGS', tag, tag, () =>
          setTagFilter((prev) => prev.filter((value) => value !== tag))
        )
      );
    }
    if (showDeprecated) {
      chips.push(
        axis(
          'PRESETS.MANAGEMENT.FILTER_DEPRECATED',
          'included',
          t('PRESETS.MANAGEMENT.SHOW_DEPRECATED'),
          () => setShowDeprecated(false)
        )
      );
    }
    return chips;
  }, [search, libraries, originFilter, nodeFilter, tagFilter, showDeprecated, t]);

  const filterBar = (
    <FilterBar>
      <FilterField label={t('PRESETS.MANAGEMENT.FILTER_SEARCH')} width="grow">
        <Input
          aria-label={t('PRESETS.MANAGEMENT.FILTER_SEARCH')}
          placeholder={t('PRESETS.MANAGEMENT.SEARCH_PLACEHOLDER')}
          value={search}
          onChange={setSearch}
        />
      </FilterField>
      <FilterField label={t('PRESETS.MANAGEMENT.FILTER_SCOPE')}>
        <FilterMultiSelect
          presentation="field"
          label={t('PRESETS.MANAGEMENT.FILTER_SCOPE')}
          emptyValueLabel={t('PRESETS.MANAGEMENT.SCOPE_ALL')}
          options={libraryOptions}
          value={libraries}
          // A real multi-select: tick the libraries to include. Both (or none) is the
          // whole visible catalog; see `scopeForLibraries` for the mapping onto the
          // API's single `scope` param.
          onChange={(values) => setLibraries(values as Library[])}
        />
      </FilterField>
      <FilterField label={t('PRESETS.MANAGEMENT.COLUMN_ORIGIN')}>
        <FilterMultiSelect
          presentation="field"
          label={t('PRESETS.MANAGEMENT.COLUMN_ORIGIN')}
          emptyValueLabel={t('PRESETS.MANAGEMENT.ALL_ORIGINS')}
          options={originOptions}
          value={originFilter}
          onChange={(values) => setOriginFilter(values as PresetOrigin[])}
        />
      </FilterField>
      <FilterField label={t('PRESETS.MANAGEMENT.COLUMN_NODE')}>
        <FilterMultiSelect
          presentation="field"
          label={t('PRESETS.MANAGEMENT.COLUMN_NODE')}
          emptyValueLabel={t('PRESETS.MANAGEMENT.ALL_NODES')}
          emptyLabel={t('PRESETS.MANAGEMENT.NO_FACET_VALUES')}
          options={nodeOptions}
          value={nodeFilter}
          onChange={setNodeFilter}
        />
      </FilterField>
      <FilterField label={t('PRESETS.MANAGEMENT.COLUMN_TAGS')}>
        <FilterMultiSelect
          presentation="field"
          label={t('PRESETS.MANAGEMENT.COLUMN_TAGS')}
          emptyValueLabel={t('PRESETS.MANAGEMENT.ALL_TAGS')}
          emptyLabel={t('PRESETS.MANAGEMENT.NO_FACET_VALUES')}
          options={tagOptions}
          value={tagFilter}
          onChange={setTagFilter}
        />
      </FilterField>
      <FilterField label={t('PRESETS.MANAGEMENT.FILTER_DEPRECATED')} width="sm">
        <FilterMultiSelect
          presentation="field"
          label={t('PRESETS.MANAGEMENT.FILTER_DEPRECATED')}
          emptyValueLabel={t('PRESETS.MANAGEMENT.DEPRECATED_HIDDEN')}
          options={[
            {
              value: 'included',
              label: t('PRESETS.MANAGEMENT.SHOW_DEPRECATED'),
            },
          ]}
          value={showDeprecated ? ['included'] : []}
          onChange={(values) => setShowDeprecated(values.includes('included'))}
        />
      </FilterField>
    </FilterBar>
  );

  return (
    <div className="space-y-4" data-testid="preset-management-page">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 className="flex items-center gap-2 text-2xl font-semibold text-text">
            <Layers className="h-6 w-6" aria-hidden="true" />
            {t('PRESETS.MANAGEMENT.TITLE')}
          </h1>
          <p className="text-sm text-text-secondary">{t('PRESETS.MANAGEMENT.SUBTITLE')}</p>
        </div>
        {/* Until now a preset could only be born on the canvas, which made the
            library's own empty state point somewhere else. */}
        <Button variant="primary" onPress={() => setCreating(true)}>
          <Plus className="h-4 w-4" aria-hidden="true" />
          {t('PRESETS.MANAGEMENT.CREATE_ACTION')}
        </Button>
      </div>

      {isDegraded && (
        <p className="text-sm text-warning" role="status" data-testid="preset-library-degraded">
          {t('PRESETS.MANAGEMENT.DEGRADED_NOTICE')}
        </p>
      )}

      <DataGridToolbar controller={grid}>{filterBar}</DataGridToolbar>

      <AppliedFilterChips chips={appliedChips} onClearAll={clearAllFilters} />

      <Surface variant="card">
        <div style={{ ['--dg-virtual-max-height' as string]: 'min(72vh, 64rem)' }}>
          <DataGrid controller={grid} showToolbar={false} />
        </div>
      </Surface>

      {/* Preset detail drawer (row click, or the provenance chip's deep link). */}
      <Dialog
        isOpen={openPreset !== null}
        onClose={() => setOpenPreset(null)}
        placement="right"
        size="xl"
        aria-label={t('PRESETS.MANAGEMENT.DETAIL_TITLE')}
      >
        {openPreset && (
          <PresetDetail
            nodeId={openPreset.nodeId}
            presetId={openPreset.presetId}
            initialPreset={openRow}
            onEdit={(preset) => {
              setOpenPreset(null);
              setEditing(preset);
            }}
            onCopy={(preset) => {
              setOpenPreset(null);
              setCopying(preset);
            }}
          />
        )}
      </Dialog>

      {creating && (
        <PresetCreateDialog
          isOpen={creating}
          onClose={() => setCreating(false)}
          // Pre-select the node the library is already filtered to, so the picker
          // does not ask a question the user just answered.
          initialNodeId={nodeFilter[0]}
          canAuthorPlatform={isPlatformAdmin}
        />
      )}
      {editing && (
        <PresetEditDialog isOpen={!!editing} onClose={() => setEditing(null)} preset={editing} />
      )}
      {copying && (
        <PresetCopyDialog isOpen={!!copying} onClose={() => setCopying(null)} preset={copying} />
      )}
      {publishing && (
        <PresetPublishDialog
          isOpen={!!publishing}
          onClose={() => setPublishing(null)}
          preset={publishing}
        />
      )}
      {sunsetting && (
        <PresetSunsetDialog
          isOpen={!!sunsetting}
          onClose={() => setSunsetting(null)}
          preset={sunsetting}
        />
      )}
      {upgrading && (
        <PresetUpgradeDialog
          isOpen={!!upgrading}
          onClose={() => setUpgrading(null)}
          preset={upgrading}
        />
      )}
      {deleting && (
        <PresetDeleteDialog
          isOpen={!!deleting}
          onClose={() => setDeleting(null)}
          preset={deleting}
          onConfirm={handleDeleteConfirmed}
          isPending={deletePreset.isPending}
        />
      )}
    </div>
  );
}

export default PresetManagementPage;
