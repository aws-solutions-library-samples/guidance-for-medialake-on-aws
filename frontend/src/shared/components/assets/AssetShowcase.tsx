/**
 * AssetShowcase — the asset-browsing orchestrator.
 *
 * One pipeline for every asset surface:
 *   dedupe → favorites merge (ONE useFavoriteStatus lookup) → sort →
 *   CardConfigProvider → useAssetCardActions(screenContext) →
 *   selection→bin auto-add → view-mode branch:
 *     grid          → VirtualCardGrid + AssetCard
 *     grid-compact  → VirtualCardGrid + CompactAssetCard
 *     list          → VirtualCardList + horizontal AssetCard
 *     table         → DataGrid (one-way selection sync into selectionStore)
 *
 * All card actions are REAL mutations (useAssetCardActions); selection is
 * the global selectionStore with modifier-aware press semantics supplied
 * by the grid engine. Zero framer-motion.
 */

import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { clsx } from 'clsx';
import { useNavigate } from '@/shared/components/navigation/spaceLinks';
import {
  AssetCard,
  CompactAssetCard,
  CardConfigProvider,
  VirtualCardGrid,
  VirtualCardList,
  CardGridSkeleton,
  useAssetCardActions,
  useAssetRangeSelectionController,
} from '@/shared/components/cards';
import type { AssetCardData, CardConfig, CardScreenContext } from '@/shared/components/cards';
import { dedupeById } from '@/shared/components/cards/grid/layoutMath';
import {
  useViewMode,
  useSortField,
  useSortDirection,
  type SortField,
  type SortDirection,
} from '@/stores/cardPreferencesStore';
import { useSelectedIds, useSelectionActions } from '@/stores/selectionStore';
import { useFavoriteStatus } from '@/features/me/hooks/useFavoriteStatus';
import { useAssetBinActions } from '@/features/asset-bin';
import { MAX_BULK_DELETE } from '@/features/assets/api';
import { cardDataToBinItem } from '@/features/asset-bin/utils/toBinItem';
import {
  DataGrid,
  useDataGrid,
  type BulkAction,
  type DataGridColumnDef,
} from '@/shared/components/ui/data-grid';
import type { SortingState } from '@tanstack/react-table';
import { CardStatusChip } from '@/shared/components/cards';
import { useI18n } from '@/i18n';
import { usePermission } from '@/authorization';
import { useAssetStatusLive } from '@/shared/components/cards/status/useAssetStatusLive';

// Props

export interface AssetShowcaseProps {
  assets: AssetCardData[];
  screenContext: CardScreenContext;
  isLoading?: boolean;
  hasNextPage?: boolean;
  isFetchingNextPage?: boolean;
  onLoadMore?: () => void;
  /** 'fixed' pins the config for embedded grids (never touches prefs). */
  sizeMode?: 'user-adjustable' | 'fixed';
  fixedConfig?: Partial<Omit<CardConfig, 'screenContext'>>;
  /**
   * Notified when a card is opened, before the navigation.
   *
   * Deliberately generic — no telemetry vocabulary in a component that browse pages also use.
   * The search page passes a handler that resolves the asset to its position in the SEARCH
   * order; this grid cannot supply that itself because it re-sorts client-side, so its rendered
   * index is not the search index.
   */
  onAssetOpen?: (asset: AssetCardData) => void;
  /**
   * The assets already arrive in the order to show — the server sorted them across the
   * whole result set — so the client-side sort is skipped. Without this the grid would
   * re-sort each loaded page by the shared card preference and contradict the server.
   */
  serverOrdered?: boolean;
  /**
   * The server sort, owned by the caller. With `serverOrdered`, table-view header clicks
   * report through `onSortChange` instead of re-sorting the loaded rows in the browser.
   */
  sort?: ShowcaseSort;
  sortableFields?: readonly SortField[];
  onSortChange?: (next: ShowcaseSort | null) => void;
  className?: string;
}

// Sorting (ported)

function sortAssets(
  assets: AssetCardData[],
  sortBy: SortField,
  sortOrder: SortDirection
): AssetCardData[] {
  const sorted = [...assets];
  sorted.sort((a, b) => {
    let compareValue: number;
    switch (sortBy) {
      case 'name':
        compareValue = a.filename.localeCompare(b.filename);
        break;
      case 'type':
        compareValue = a.fileType.localeCompare(b.fileType);
        break;
      case 'size':
        // Raw byte counts — formatted strings ("900 KB" vs "1.2 MB") are
        // not comparable. Missing sizes sort first ascending.
        compareValue = (a.sizeBytes ?? 0) - (b.sizeBytes ?? 0);
        break;
      case 'owner':
        compareValue = (a.owner?.name || '').localeCompare(b.owner?.name || '');
        break;
      case 'dateCreated':
        // Raw epoch ms — locale display strings don't parse (FR breaks).
        compareValue = (a.createdAtMs ?? 0) - (b.createdAtMs ?? 0);
        break;
      case 'dateModified':
        compareValue = (a.updatedAtMs ?? 0) - (b.updatedAtMs ?? 0);
        break;
      default:
        compareValue = 0; // relevance = server order
    }
    return sortOrder === 'asc' ? compareValue : -compareValue;
  });
  return sorted;
}

// Empty state

function EmptyState() {
  const { t } = useI18n('assets');
  // Only suggest uploading to someone who can: the Upload button is gated on the
  // same check (TopBar), and a viewer told to "upload assets" has no way to.
  const { can } = usePermission();
  const description = can('create', 'Asset')
    ? t('SHOWCASE.EMPTY_DESCRIPTION')
    : t('SHOWCASE.EMPTY_DESCRIPTION_READ_ONLY');
  return (
    <div className="flex flex-col items-center justify-center px-4 py-16 text-center">
      <p className="text-lg font-medium text-text">{t('SHOWCASE.EMPTY_TITLE')}</p>
      <p className="mt-2 text-sm text-text-secondary">{description}</p>
    </div>
  );
}

// Table view

/** A sort the showcase's OWNER controls (the assets page keeps it in the URL). */
export interface ShowcaseSort {
  field: SortField;
  direction: SortDirection;
}

/**
 * Card sort field ↔ table column, for the columns a server-ordered table can sort by.
 * Only these columns get a header sort affordance in server mode — a column the server
 * cannot order by must not look sortable.
 */
const COLUMN_FOR_SORT_FIELD: Partial<Record<SortField, string>> = {
  name: 'filename',
  dateCreated: 'dateCreated',
  dateModified: 'dateModified',
};

/** Server-mode table input: paging and the externally controlled sort. */
interface AssetTableServer {
  hasNextPage: boolean;
  isFetchingNextPage: boolean;
  onLoadMore?: () => void;
  sort: ShowcaseSort;
  /** Card sort fields the server can serve; other columns are not sortable. */
  sortableFields: readonly SortField[];
  /** `null` = the header sort was cleared; the owner falls back to its default. */
  onSortChange: (next: ShowcaseSort | null) => void;
}

function AssetTable({
  assets,
  onOpen,
  server,
  bulkActions,
}: {
  assets: AssetCardData[];
  onOpen: (a: AssetCardData) => void;
  /** Present ⇒ sort headers drive the SERVER sort and rows page by cursor. */
  server?: AssetTableServer;
  bulkActions?: BulkAction[];
}) {
  const { t } = useI18n(['assets', 'common']);
  const isServer = Boolean(server);
  // A string key, so the column set (which the grid requires to be referentially stable)
  // is rebuilt only when the SET of server-sortable fields changes, not on every render.
  const sortableKey = (server?.sortableFields ?? []).join(',');

  const columns = useMemo<DataGridColumnDef<AssetCardData>[]>(() => {
    const sortable = new Set(
      sortableKey
        .split(',')
        .filter(Boolean)
        .map((f) => COLUMN_FOR_SORT_FIELD[f as SortField])
    );
    // In server mode a column is sortable exactly when it carries `meta.sortField`
    // (DataGrid derives `enableSorting` from it). The value is the CARD sort field, which
    // the owner maps to the profile's server key — so this table never learns profile ids.
    // Every other column is left without one, so it offers no sort it cannot honour.
    const sortMeta = (columnId: string, field: SortField) =>
      isServer && sortable.has(columnId) ? { meta: { sortField: field } } : {};
    return [
      {
        id: 'thumbnail',
        header: '',
        enableSorting: false,
        size: 56,
        cell: ({ row }) =>
          row.original.thumbnail ? (
            <img
              src={row.original.thumbnail}
              alt=""
              aria-hidden="true"
              className="h-9 w-12 rounded object-cover"
              loading="lazy"
            />
          ) : (
            <div className="h-9 w-12 rounded bg-[var(--card-media-placeholder)]" />
          ),
      },
      {
        id: 'filename',
        accessorKey: 'filename',
        ...sortMeta('filename', 'name'),
        header: t('FIELDS.FILENAME'),
        cell: ({ row }) => (
          <span className="font-medium text-[var(--color-text)]">{row.original.filename}</span>
        ),
      },
      { id: 'fileType', accessorKey: 'fileType', header: t('FIELDS.FILE_TYPE') },
      {
        id: 'fileSize',
        // Sort on raw bytes; render the formatted string.
        accessorFn: (row) => row.sizeBytes ?? 0,
        header: t('FIELDS.FILE_SIZE'),
        cell: ({ row }) => row.original.fileSize ?? '',
      },
      {
        id: 'status',
        accessorKey: 'status',
        header: t('FIELD.STATUS'),
        cell: ({ row }) => (
          <span className="relative inline-block h-5 min-w-16">
            <CardStatusChip status={row.original.status} className="!static" />
          </span>
        ),
      },
      {
        id: 'dateCreated',
        // Sort on raw epoch ms; render the locale-formatted string.
        accessorFn: (row) => row.createdAtMs ?? 0,
        ...sortMeta('dateCreated', 'dateCreated'),
        header: t('FIELDS.DATE_CREATED'),
        cell: ({ row }) => row.original.dateCreated,
      },
      {
        id: 'dateModified',
        accessorFn: (row) => row.updatedAtMs ?? 0,
        ...sortMeta('dateModified', 'dateModified'),
        header: t('FIELDS.DATE_MODIFIED'),
        cell: ({ row }) => row.original.dateModified,
      },
      {
        id: 'tags',
        header: t('FIELDS.TAGS'),
        enableSorting: false,
        cell: ({ row }) => (
          <span className="text-[var(--color-text-secondary)]">
            {(row.original.tags ?? []).join(', ')}
          </span>
        ),
      },
    ];
  }, [t, isServer, sortableKey]);

  const sortColumn = server ? COLUMN_FOR_SORT_FIELD[server.sort.field] : undefined;
  const onServerSort = server?.onSortChange;
  const onSortingChange = useCallback(
    (sorting: SortingState) => {
      if (!onServerSort) return;
      const first = sorting[0];
      const field = first
        ? (Object.entries(COLUMN_FOR_SORT_FIELD).find(([, col]) => col === first.id)?.[0] as
            SortField | undefined)
        : undefined;
      onServerSort(field ? { field, direction: first.desc ? 'desc' : 'asc' } : null);
    },
    [onServerSort]
  );

  const grid = useDataGrid<AssetCardData>({
    gridId: 'assets.table',
    columns,
    getRowId: (r) => r.id,
    // Server mode: rows arrive in SERVER order and the grid must not re-sort them; the
    // header reports sort changes to the owner, which refetches.
    ...(server
      ? {
          server: {
            rows: assets,
            isLoading: false,
            isFetchingNextPage: server.isFetchingNextPage,
            hasMore: server.hasNextPage,
            fetchNextPage: () => server.onLoadMore?.(),
            isError: false,
            refetch: () => undefined,
          },
          onSortingChange,
          initialSorting: sortColumn
            ? [{ id: sortColumn, desc: server.sort.direction === 'desc' }]
            : [],
          infiniteScroll: true,
        }
      : { data: assets }),
    features: { selection: true, globalFilter: false },
    bulkActions,
    onRowClick: onOpen,
    'aria-label': t('TITLE'),
  });

  // ONE-WAY selection bridge: DataGrid (uncontrolled TanStack selection) →
  // global selectionStore, so selected rows feed the bin auto-add in table
  // view too. Guarded: only writes when the sets actually differ
  // (spec risk #5 — no feedback loop is possible since nothing writes back).
  const gridSelected = grid.selection.selectedIds;
  const storeSelected = useSelectedIds();
  const { clear, add } = useSelectionActions();
  useEffect(() => {
    const gridSet = new Set(gridSelected.map(String));
    if (gridSet.size === storeSelected.length && storeSelected.every((id) => gridSet.has(id))) {
      return;
    }
    clear();
    if (gridSet.size > 0) add(Array.from(gridSet));
  }, [gridSelected, storeSelected, clear, add]);

  return <DataGrid controller={grid} />;
}

// Stable sorting — rendered cards NEVER move

/**
 * Client-sorting an incrementally loaded list re-sorts the WHOLE list on
 * every arriving page — new items interleave into rows the user is already
 * looking at, and the screen reshuffles repeatedly until loading finishes.
 *
 * This hook makes ordering append-only: a full sort applies exactly twice —
 * when the first data arrives (nothing rendered yet) and when the user
 * explicitly changes the sort (that reshuffle is user intent). Every page
 * that arrives afterwards is FOLDED into the committed order as a sorted
 * append: new items sort among themselves and attach at the end, and
 * already-rendered cards keep their exact positions forever. Nothing else
 * (favorites resolving, WS status patches, background refetches) can
 * reorder the grid.
 *
 * Trade-off: the loaded list is only globally sorted for the first page —
 * standard infinite-scroll behavior (later pages append). A remount or a
 * sort change re-sorts everything loaded so far.
 */
function useStableSort(
  items: AssetCardData[],
  sortBy: SortField,
  sortOrder: SortDirection
): AssetCardData[] {
  const sortKey = `${sortBy}:${sortOrder}`;
  const [committed, setCommitted] = useState<{ key: string; ids: string[] }>({
    key: sortKey,
    ids: [],
  });

  // Render-adjust pattern (guarded setState during render, per React docs
  // "storing information from previous renders") — React re-runs this
  // component immediately with the new state before committing to the DOM.
  if (committed.key !== sortKey || (committed.ids.length === 0 && items.length > 0)) {
    // Sort change or first data: adopt the full sorted order.
    setCommitted({
      key: sortKey,
      ids: sortAssets(items, sortBy, sortOrder).map((i) => i.id),
    });
  } else {
    // New items (pagination): fold them into the committed order as a
    // sorted append — committed positions never change.
    const known = new Set(committed.ids);
    const fresh = items.filter((i) => !known.has(i.id));
    if (fresh.length > 0) {
      setCommitted({
        key: sortKey,
        ids: [...committed.ids, ...sortAssets(fresh, sortBy, sortOrder).map((i) => i.id)],
      });
    }
  }

  return useMemo(() => {
    const byId = new Map(items.map((i) => [i.id, i]));
    const out: AssetCardData[] = [];
    for (const id of committed.ids) {
      const item = byId.get(id);
      if (item) out.push(item);
    }
    // Safety net for the transient render before the adjust settles: any
    // not-yet-committed item appends sorted.
    if (out.length < items.length) {
      const placed = new Set(committed.ids);
      for (const item of sortAssets(
        items.filter((i) => !placed.has(i.id)),
        sortBy,
        sortOrder
      )) {
        out.push(item);
      }
    }
    return out;
  }, [items, sortBy, sortOrder, committed]);
}

// Main component

export function AssetShowcase({
  assets,
  screenContext,
  isLoading = false,
  hasNextPage = false,
  isFetchingNextPage = false,
  onLoadMore,
  sizeMode = 'user-adjustable',
  fixedConfig,
  onAssetOpen,
  serverOrdered = false,
  sort,
  sortableFields,
  onSortChange,
  className,
}: AssetShowcaseProps) {
  const { t } = useI18n('assets');
  const navigate = useNavigate();
  const viewMode = useViewMode();
  const sortBy = useSortField();
  const sortOrder = useSortDirection();

  // Live status: tenant-channel WS frames patch cached lists in place
  // (silent no-op when the backend emits no asset.status frames).
  useAssetStatusLive();

  // Favorites merge: ONE lookup for the assets shown → O(1) per card. The actions
  // hook below asks about the same ids, so react-query serves both from one request.
  const uniqueAssets = useMemo(() => dedupeById(assets), [assets]);
  const assetIds = useMemo(() => uniqueAssets.map((asset) => asset.id), [uniqueAssets]);
  const { favoriteIds: favoriteSet } = useFavoriteStatus('asset', assetIds);

  const merged = useMemo(
    () =>
      uniqueAssets.map((asset) =>
        favoriteSet.has(asset.id) === (asset.isFavorited ?? false)
          ? asset
          : { ...asset, isFavorited: favoriteSet.has(asset.id) }
      ),
    [uniqueAssets, favoriteSet]
  );

  // Append-only order: full sort at first data / sort change, never after. Always called
  // (hook order), and ignored when the server already ordered the list.
  const clientSorted = useStableSort(merged, sortBy, sortOrder);
  const items = serverOrdered ? merged : clientSorted;

  // REAL mutations + grid-hosted dialogs.
  const { getActions, dialogs, canDeleteAsset, requestBulkDelete } = useAssetCardActions(
    screenContext,
    assetIds
  );
  const selectionController = useAssetRangeSelectionController<AssetCardData>();

  // Selecting cards feeds the asset bin automatically (no modal): every id
  // NEWLY added to the global selection is appended to the bin. Deselecting
  // never removes — the bin is curated from the bin panel itself.
  const { addItems: addItemsToBin } = useAssetBinActions();
  const selectedIds = useSelectedIds();
  const prevSelectedRef = useRef<ReadonlySet<string>>(new Set());
  useEffect(() => {
    const prev = prevSelectedRef.current;
    prevSelectedRef.current = new Set(selectedIds);
    const newIds = selectedIds.filter((id) => !prev.has(id));
    if (newIds.length === 0) return;
    const byId = new Map(items.map((i) => [i.id, i]));
    const toAdd = newIds.flatMap((id) => {
      const item = byId.get(id);
      return item ? [cardDataToBinItem(item)] : [];
    });
    if (toAdd.length > 0) addItemsToBin(toAdd);
  }, [selectedIds, items, addItemsToBin]);

  const openAsset = (asset: AssetCardData) => {
    // Before the navigation and not awaited: the search page's handler is fire-and-forget, so
    // notifying first guarantees the open is seen even though the navigation unmounts this grid.
    onAssetOpen?.(asset);
    // Opened from search, the asset page's breadcrumb leads back to the results; the
    // moment rows of a blended search already say so (`resultRowTarget`).
    void navigate({
      to: '/assets/$assetId',
      params: { assetId: asset.id },
      ...(screenContext === 'search' ? { search: { source: 'search' as const } } : {}),
    });
  };

  const gridProps = {
    hasNextPage,
    isFetchingNextPage,
    onLoadMore,
    onOpen: openAsset,
    selectionController,
    'aria-label': t('TITLE'),
  } as const;

  return (
    <CardConfigProvider
      screenContext={screenContext}
      sizeMode={sizeMode}
      fixedConfig={fixedConfig}
      orientation={viewMode === 'list' ? 'horizontal' : undefined}
    >
      <div className={clsx('w-full', className)}>
        {isLoading ? (
          <CardGridSkeleton variant={viewMode === 'grid-compact' ? 'compact' : 'full'} />
        ) : items.length === 0 ? (
          <EmptyState />
        ) : viewMode === 'table' ? (
          <AssetTable
            // Remounted when the owner's sort changes elsewhere (the sort menu, the URL),
            // so the header indicator always shows the order the rows are actually in.
            key={serverOrdered && sort ? `${sort.field}:${sort.direction}` : 'client'}
            assets={items}
            onOpen={openAsset}
            server={
              serverOrdered && sort && onSortChange
                ? {
                    hasNextPage,
                    isFetchingNextPage,
                    onLoadMore,
                    sort,
                    sortableFields: sortableFields ?? [],
                    onSortChange,
                  }
                : undefined
            }
            bulkActions={[
              {
                id: 'delete',
                label: t('CARD_ACTIONS.BULK_DELETE'),
                variant: 'danger',
                // The bulk route's own bound, not the shared 100-row default.
                maxBatchSize: MAX_BULK_DELETE,
                // Greyed out when none of the selected rows may be deleted.
                isDisabled: !items.some((i) => selectedIds.includes(i.id) && canDeleteAsset(i)),
                onAction: (ids) => {
                  const wanted = new Set(ids.map(String));
                  requestBulkDelete(items.filter((i) => wanted.has(i.id)));
                },
              },
            ]}
          />
        ) : viewMode === 'list' ? (
          <VirtualCardList
            {...gridProps}
            items={items}
            renderCard={(item, onPress) => (
              <AssetCard data={item} getActions={getActions} onPress={onPress} selectable />
            )}
          />
        ) : viewMode === 'grid-compact' ? (
          <VirtualCardGrid
            {...gridProps}
            items={items}
            variant="compact"
            renderCard={(item, onPress) => (
              <CompactAssetCard data={item} getActions={getActions} onPress={onPress} selectable />
            )}
          />
        ) : (
          <VirtualCardGrid
            {...gridProps}
            items={items}
            renderCard={(item, onPress) => (
              <AssetCard data={item} getActions={getActions} onPress={onPress} selectable />
            )}
          />
        )}

        {dialogs}
      </div>
    </CardConfigProvider>
  );
}
