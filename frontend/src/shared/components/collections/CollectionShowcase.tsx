/**
 * CollectionShowcase — the collection-browsing orchestrator.
 *
 * The collections counterpart to {@link AssetShowcase}: one pipeline for every
 * collection surface, branching on view mode.
 *
 *     CardConfigProvider → useCollectionCardActions → view-mode branch:
 *       grid          → VirtualCardGrid + CollectionCard
 *       grid-compact  → VirtualCardGrid + CompactCollectionCard
 *       list          → VirtualCardList + horizontal CollectionCard
 *       table         → DataGrid
 *
 * Until now the collections page was a plain CSS grid rendering one card family,
 * with no virtualization and no route to the compact, list or table views that
 * already existed for assets. `CompactCollectionCard` was literally unreachable from
 * the collections page.
 *
 * ## Two deliberate differences from AssetShowcase
 *
 * **Sorting is NOT done here.** AssetShowcase client-sorts, and needs an elaborate
 * append-only `useStableSort` so an arriving page cannot reshuffle cards the user is
 * already reading. Collections sort **server-side** — the list route takes `sortBy`
 * and `sortOrder` — which is strictly better: it orders the whole result set rather
 * than only the pages fetched so far, so "most assets" means it across every
 * collection, not just the loaded ones. Re-sorting here would fight the server and
 * reintroduce exactly the reshuffling AssetShowcase works to avoid.
 *
 * **No selection or bin integration.** Selecting collections has no destination:
 * there is no collection bin, and no bulk operation takes a set of collections. A
 * checkbox that leads nowhere is worse than no checkbox.
 */

import { useMemo } from 'react';
import { useNavigate } from '@tanstack/react-router';
import { clsx } from 'clsx';
import { FolderOpen, Share2, Sparkles } from 'lucide-react';
import {
  CardConfigProvider,
  CardGridSkeleton,
  CollectionCard,
  CompactCollectionCard,
  VirtualCardGrid,
  VirtualCardList,
  useCollectionCardActions,
} from '@/shared/components/cards';
import type { CardConfig, CardScreenContext, CollectionCardData } from '@/shared/components/cards';
import { dedupeById } from '@/shared/components/cards/grid/layoutMath';
import { DataGrid, useDataGrid, type DataGridColumnDef } from '@/shared/components/ui/data-grid';
import { useViewMode } from '@/stores/cardPreferencesStore';
import { formatRelativeTime } from '@/shared/utils/format';
import { useI18n } from '@/i18n';

export interface CollectionShowcaseProps {
  collections: CollectionCardData[];
  screenContext: CardScreenContext;
  isLoading?: boolean;
  hasNextPage?: boolean;
  isFetchingNextPage?: boolean;
  onLoadMore?: () => void;
  /** Message shown when there is nothing to display (search vs truly empty). */
  emptyMessage?: string;
  /** 'fixed' pins the config for embedded grids (never touches prefs). */
  sizeMode?: 'user-adjustable' | 'fixed';
  fixedConfig?: Partial<Omit<CardConfig, 'screenContext'>>;
  className?: string;
}

function EmptyState({ message }: { message?: string }) {
  const { t } = useI18n('collections');
  return (
    <div
      className="flex flex-col items-center justify-center gap-2 py-16 text-center"
      data-testid="collections-empty"
    >
      <FolderOpen className="h-8 w-8 text-[var(--color-text-secondary)]" aria-hidden="true" />
      <p className="text-sm text-[var(--color-text-secondary)]">{message ?? t('EMPTY')}</p>
    </div>
  );
}

/** Table view — the same data as a card, in columns that can be sorted and scanned. */
function CollectionTable({
  collections,
  onOpen,
}: {
  collections: CollectionCardData[];
  onOpen: (c: CollectionCardData) => void;
}) {
  const { t } = useI18n(['collections', 'common']);

  const columns = useMemo<DataGridColumnDef<CollectionCardData>[]>(
    () => [
      {
        id: 'name',
        accessorKey: 'name',
        header: t('FIELDS.NAME'),
        cell: ({ row }) => (
          <span className="flex min-w-0 items-center gap-2">
            {/* The accent colour is the card's identity marker; keeping it here means
                a collection looks like itself in every view. */}
            {row.original.color ? (
              <span
                className="h-2.5 w-2.5 shrink-0 rounded-sm"
                style={{ backgroundColor: row.original.color }}
                aria-hidden="true"
              />
            ) : null}
            <span className="truncate font-medium text-[var(--color-text)]">
              {row.original.name}
            </span>
          </span>
        ),
      },
      {
        id: 'assetCount',
        // Sort on the number, not a formatted string.
        accessorFn: (row) => row.totalAssetCount ?? row.assetCount,
        header: t('FIELDS.ASSET_COUNT'),
      },
      {
        id: 'subCollectionCount',
        accessorKey: 'subCollectionCount',
        header: t('FIELDS.SUB_COLLECTIONS'),
      },
      {
        id: 'owner',
        accessorFn: (row) => row.owner?.name ?? '',
        header: t('FIELDS.OWNER'),
        cell: ({ row }) => (
          <span className="text-[var(--color-text-secondary)]">{row.original.owner?.name}</span>
        ),
      },
      {
        id: 'membership',
        accessorFn: (row) => row.membershipType ?? 'manual',
        header: t('FIELDS.MEMBERSHIP'),
        cell: ({ row }) => {
          const smart =
            row.original.membershipType === 'dynamic' || row.original.membershipType === 'hybrid';
          return (
            <span className="flex items-center gap-1 text-[var(--color-text-secondary)]">
              {smart && <Sparkles className="h-3.5 w-3.5" aria-hidden="true" />}
              {smart ? t('CARD.SMART_COLLECTION') : t('FIELDS.MANUAL')}
            </span>
          );
        },
      },
      {
        id: 'isShared',
        accessorFn: (row) => (row.isShared ? 1 : 0),
        header: t('FIELDS.SHARED'),
        cell: ({ row }) =>
          row.original.isShared ? (
            <span className="flex items-center gap-1 text-[var(--color-text-secondary)]">
              <Share2 className="h-3.5 w-3.5" aria-hidden="true" />
              {t('CARD.SHARE_SCOPE.SHARED')}
            </span>
          ) : null,
      },
      {
        id: 'updatedAt',
        accessorKey: 'updatedAt',
        header: t('FIELDS.UPDATED'),
        // Relative for scanning, exact on hover — an ISO string is unreadable and a
        // formatted one cannot be compared.
        cell: ({ row }) => (
          <span title={row.original.updatedAt} className="text-[var(--color-text-secondary)]">
            {formatRelativeTime(row.original.updatedAt)}
          </span>
        ),
      },
    ],
    [t]
  );

  const grid = useDataGrid<CollectionCardData>({
    gridId: 'collections.table',
    columns,
    getRowId: (r) => r.id,
    data: collections,
    // No selection: nothing consumes a set of collections, so a checkbox column
    // would be a control that leads nowhere.
    features: { selection: false, globalFilter: false },
    onRowClick: onOpen,
    'aria-label': t('TYPES.ALL'),
  });

  return <DataGrid controller={grid} />;
}

export function CollectionShowcase({
  collections,
  screenContext,
  isLoading = false,
  hasNextPage,
  isFetchingNextPage,
  onLoadMore,
  emptyMessage,
  sizeMode = 'user-adjustable',
  fixedConfig,
  className,
}: CollectionShowcaseProps) {
  const { t } = useI18n('collections');
  const navigate = useNavigate();
  const viewMode = useViewMode();

  // Duplicate ids would collide as React keys and as virtualizer measurements.
  const items = useMemo(() => dedupeById(collections), [collections]);

  const { getActions, dialogs } = useCollectionCardActions();

  const open = (collection: CollectionCardData) =>
    void navigate({
      to: '/collections/$collectionId',
      params: { collectionId: collection.id },
    });

  const gridProps = {
    hasNextPage,
    isFetchingNextPage,
    onLoadMore,
    onOpen: open,
    'aria-label': t('TYPES.ALL'),
  } as const;

  return (
    <CardConfigProvider
      screenContext={screenContext}
      sizeMode={sizeMode}
      fixedConfig={fixedConfig}
      orientation={viewMode === 'list' ? 'horizontal' : undefined}
    >
      <div className={clsx('w-full', className)} data-testid="collection-showcase">
        {isLoading ? (
          <CardGridSkeleton variant={viewMode === 'grid-compact' ? 'compact' : 'full'} />
        ) : items.length === 0 ? (
          <EmptyState message={emptyMessage} />
        ) : viewMode === 'table' ? (
          <CollectionTable collections={items} onOpen={open} />
        ) : viewMode === 'list' ? (
          <VirtualCardList
            {...gridProps}
            items={items}
            renderCard={(item, onPress) => (
              <CollectionCard data={item} getActions={getActions} onPress={onPress} />
            )}
          />
        ) : viewMode === 'grid-compact' ? (
          <VirtualCardGrid
            {...gridProps}
            items={items}
            variant="compact"
            renderCard={(item, onPress) => <CompactCollectionCard data={item} onPress={onPress} />}
          />
        ) : (
          <VirtualCardGrid
            {...gridProps}
            items={items}
            renderCard={(item, onPress) => (
              <CollectionCard data={item} getActions={getActions} onPress={onPress} />
            )}
          />
        )}

        {dialogs}
      </div>
    </CardConfigProvider>
  );
}
