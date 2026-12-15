/**
 * ItemsSection: the paged, virtualized grid of a collection's items.
 *
 * Two sources feed the one grid:
 *
 * - **Manual order** (the default): `GET items`, a cursor page at a time, hydrated in batches.
 *   This is the only mode that can reorder, because the order is the collection's own.
 * - **Search**: when the person types a query or picks a sort, the grid shows
 *   `useContentSearch` with `filters.collectionId`, so the same filters and sorts as the Search
 *   page apply inside the collection. Entities are not content-search documents, so they show
 *   in manual order only.
 *
 * Adding: drop assets from the asset bin, or items dragged from another collection's grid, on
 * the grid. Removing, reordering (drag onto a card, or Alt+Arrow) and the bulk bar need
 * `contributor`. Everything else a viewer can do is read.
 */

import { useCallback, useEffect, useMemo, useState, type DragEvent } from 'react';
import { useNavigate } from '@tanstack/react-router';
import { Link } from '@tanstack/react-router';
import { Search as SearchIcon } from 'lucide-react';
import { CardConfigProvider, CardGridSkeleton, VirtualCardGrid } from '@/shared/components/cards';
import { AddToCollectionDialog } from '@/shared/components/cards/actions/AddToCollectionDialog';
import {
  Button,
  Input,
  Select,
  SelectItem,
  Spinner,
  toast,
} from '@/shared/components/ui/primitives';
import { TIMELINE_ASSET_DRAG_MIME, parseTimelineAssetDrag } from '@/shared/dnd';
import type { Ref } from '@/shared/types/ref';
import { useDebouncedValue } from '@/hooks/useDebouncedValue';
import { useContentSearch, useSearchCapabilities } from '@/features/search/api';
import { useI18n } from '@/i18n';
import {
  useAddItems,
  useCollectionItems,
  useHydratedItems,
  useMoveItem,
  useRemoveItems,
} from '../api';
import { addFailureReasonKeys } from '../api/itemFailures';
import { MAX_ITEMS_PER_CALL, type CollectionSummary } from '../types';
import { BulkSelectionBar } from './BulkSelectionBar';
import { ITEM_CARD_CHROME, ITEM_DRAG_TYPE, ItemCard } from './ItemCard';
import { searchHitToGridItem, toGridItem, type GridItem } from './gridItems';
import { refFromKey } from './itemRef';
import { dropAtEnd, dropBefore, stepNeighbours } from './reorder';
import { useGridSelection } from './useGridSelection';

export interface ItemsSectionProps {
  collection: { id: string; name: string };
  /**
   * The collection as a summary. Needed for the type's `itemMenu` and `bulkBar` actions; when
   * absent no action slot is shown. Actions are hidden in search mode, where a hit's key is
   * not always an item ref key.
   */
  summary?: CollectionSummary;
  canContribute: boolean;
  hasRules: boolean;
}

const MANUAL = '__manual__';
const SEARCH_PAGE = 48;

/** `title` -> `Title`, `date_created` -> `Date created`. */
export function humanizeFieldId(fieldId: string): string {
  const spaced = fieldId.replace(/[_.-]+/g, ' ').replace(/([a-z])([A-Z])/g, '$1 $2');
  return spaced.charAt(0).toUpperCase() + spaced.slice(1).toLowerCase();
}

interface DragPayload {
  collectionId: string;
  refKeys: string[];
}

function readPayload(event: DragEvent): DragPayload | null {
  try {
    const raw = event.dataTransfer.getData(ITEM_DRAG_TYPE);
    return raw ? (JSON.parse(raw) as DragPayload) : null;
  } catch {
    return null;
  }
}

export function ItemsSection({ collection, summary, canContribute, hasRules }: ItemsSectionProps) {
  const { t } = useI18n(['collections', 'common']);
  const navigate = useNavigate();
  const collectionId = collection.id;

  // ---- search and sort ----
  const [queryText, setQueryText] = useState('');
  const query = useDebouncedValue(queryText.trim());
  const [sortField, setSortField] = useState<string>(MANUAL);
  const [sortOrder, setSortOrder] = useState<'asc' | 'desc'>('desc');
  const searchMode = query !== '' || sortField !== MANUAL;
  const capabilities = useSearchCapabilities({ enabled: true });
  const sortFields = useMemo(
    () =>
      (capabilities.data?.sorts ?? []).map((s) => ({
        id: s.fieldId,
        label: s.label || humanizeFieldId(s.fieldId),
      })),
    [capabilities.data]
  );

  // ---- the two sources ----
  const list = useCollectionItems(collectionId, { enabled: !searchMode });
  const search = useContentSearch(
    { query, collectionId },
    {
      field: sortField === MANUAL ? 'relevance' : sortField,
      order: sortField === MANUAL ? 'desc' : sortOrder,
    },
    SEARCH_PAGE,
    { enabled: searchMode }
  );
  const active = searchMode ? search : list;

  const entries = useMemo(
    () => (searchMode ? [] : (list.data?.pages.flatMap((page) => page.data.items) ?? [])),
    [searchMode, list.data]
  );
  const { map: hydrated, isLoading: isHydrating } = useHydratedItems(entries);

  const items = useMemo<GridItem[]>(() => {
    if (searchMode) {
      return (search.data?.pages.flatMap((page) => page.items) ?? []).map(searchHitToGridItem);
    }
    return entries.map((entry) => ({ ...toGridItem(entry), hydrated: hydrated[entry.refKey] }));
  }, [searchMode, search.data, entries, hydrated]);

  // ---- selection ----
  const selection = useGridSelection();
  const { retain } = selection;
  useEffect(() => retain(new Set(items.map((item) => item.id))), [items, retain]);

  // ---- writes ----
  const addItems = useAddItems();
  const removeItems = useRemoveItems();
  const moveItem = useMoveItem();
  const [removingKeys, setRemovingKeys] = useState<ReadonlySet<string>>(() => new Set());
  const [copyOpen, setCopyOpen] = useState(false);

  const removeKeys = useCallback(
    async (refKeys: string[]) => {
      setRemovingKeys((prev) => new Set([...prev, ...refKeys]));
      let failed = 0;
      try {
        for (let at = 0; at < refKeys.length; at += MAX_ITEMS_PER_CALL) {
          const batch = refKeys.slice(at, at + MAX_ITEMS_PER_CALL);
          try {
            const result = await removeItems.mutateAsync({
              collectionId,
              data: { refKeys: batch },
            });
            failed += result.summary.failed;
          } catch {
            failed += batch.length;
          }
        }
      } finally {
        setRemovingKeys((prev) => new Set([...prev].filter((key) => !refKeys.includes(key))));
      }
      if (failed === 0) toast.success(t('DETAIL.ASSET_REMOVED'));
      else toast.error(t('ITEMS.REMOVE_PARTIAL', { count: failed }));
      selection.clear();
    },
    [collectionId, removeItems, selection, t]
  );

  const orderedKeys = useMemo(() => items.map((item) => item.refKey), [items]);
  const canReorder = canContribute && !searchMode;

  const reorder = useCallback(
    (refKey: string, neighbours: { after: string | null; before: string | null } | null) => {
      if (!neighbours) return;
      moveItem.mutate(
        { collectionId, refKey, data: neighbours },
        { onError: () => toast.error(t('ITEMS.REORDER_ERROR')) }
      );
    },
    [collectionId, moveItem, t]
  );

  const addRefs = useCallback(
    (refs: Ref[]) => {
      if (refs.length === 0) return;
      addItems.mutate(
        { collectionId, data: { items: refs.slice(0, MAX_ITEMS_PER_CALL) } },
        {
          onSuccess: (result) => {
            const { added, skipped, failed } = result.summary;
            if (failed > 0) {
              const reasons = addFailureReasonKeys(result.results).map((key) => t(key));
              toast.warning([t('ITEMS.ADD_PARTIAL', { count: failed }), ...reasons].join(' '));
            } else if (added === 0 && skipped > 0) toast.info(t('ITEMS.ADD_ALREADY'));
            else toast.success(t('ITEMS.ADDED', { count: added }));
          },
          onError: () => toast.error(t('ITEMS.ADD_ERROR')),
        }
      );
    },
    [addItems, collectionId, t]
  );

  // ---- drag and drop ----
  const onCardDragStart = (item: GridItem) => (event: DragEvent) => {
    const keys = selection.selected.has(item.id) ? [...selection.selected] : [item.refKey];
    event.dataTransfer.effectAllowed = 'copyMove';
    event.dataTransfer.setData(ITEM_DRAG_TYPE, JSON.stringify({ collectionId, refKeys: keys }));
    event.dataTransfer.setData('text/plain', item.refKey);
  };

  /** A drop from another source adds; a drop of this grid's own card reorders. */
  const handleDrop = (event: DragEvent, target: GridItem | null) => {
    if (!canContribute) return;
    const own = readPayload(event);
    if (own) {
      event.preventDefault();
      event.stopPropagation();
      if (own.collectionId === collectionId) {
        if (searchMode || own.refKeys.length !== 1) return;
        const moved = own.refKeys[0];
        reorder(
          moved,
          target ? dropBefore(orderedKeys, moved, target.refKey) : dropAtEnd(orderedKeys, moved)
        );
      } else {
        addRefs(own.refKeys.map(refFromKey).filter((ref): ref is Ref => ref !== null));
      }
      return;
    }
    const bin = parseTimelineAssetDrag(event.dataTransfer.getData(TIMELINE_ASSET_DRAG_MIME));
    if (bin) {
      event.preventDefault();
      event.stopPropagation();
      addRefs(bin.items.map((entry) => entry.ref));
    }
  };

  const acceptsDrop = (event: DragEvent) =>
    canContribute &&
    (event.dataTransfer.types.includes(ITEM_DRAG_TYPE) ||
      event.dataTransfer.types.includes(TIMELINE_ASSET_DRAG_MIME));

  // ---- opening ----
  const onOpen = (item: GridItem) => {
    if (item.kind === 'entity') {
      if (item.hydrated?.state === 'found') {
        void navigate({ to: '/metadata/entities/$entityId', params: { entityId: item.refId } });
      }
      return;
    }
    if (item.hydrated?.state !== 'found') return;
    void navigate({
      to: '/assets/$assetId',
      params: { assetId: item.refId },
      search: { source: 'collection', sourceId: collectionId, sourceName: collection.name },
    });
  };

  const selectedRefs = useMemo(
    () =>
      items
        .filter((item) => selection.selected.has(item.id))
        .map((item) => item.ref)
        .filter((ref): ref is Ref => ref !== null),
    [items, selection.selected]
  );

  const isInitialLoading = active.isLoading;
  const isEmpty = !isInitialLoading && !active.isError && items.length === 0;

  return (
    <section aria-labelledby="items-heading" data-testid="items-section">
      <div className="mb-3 flex flex-wrap items-end justify-between gap-3">
        <h2 id="items-heading" className="text-lg font-semibold text-[var(--color-text)]">
          {t('DETAIL.CONTENTS')}
        </h2>
        <div className="flex flex-wrap items-end gap-2">
          <div className="relative">
            <SearchIcon
              className="pointer-events-none absolute left-2 top-1/2 h-4 w-4 -translate-y-1/2 text-[var(--color-text-secondary)]"
              aria-hidden="true"
            />
            <Input
              aria-label={t('ITEMS.SEARCH_LABEL')}
              placeholder={t('ITEMS.SEARCH_PLACEHOLDER')}
              value={queryText}
              onChange={setQueryText}
              className="pl-7"
              data-testid="items-search"
            />
          </div>
          <Select
            label={t('ITEMS.SORT_LABEL')}
            selectedKey={sortField}
            onSelectionChange={(key) => key && setSortField(String(key))}
            items={[{ id: MANUAL, label: t('ITEMS.SORT_MANUAL') }, ...sortFields]}
            data-testid="items-sort"
          >
            {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
          </Select>
          {sortField !== MANUAL && (
            <Button
              variant="secondary"
              size="sm"
              onPress={() => setSortOrder((order) => (order === 'asc' ? 'desc' : 'asc'))}
              data-testid="items-sort-order"
            >
              {sortOrder === 'asc' ? t('ITEMS.ORDER_ASC') : t('ITEMS.ORDER_DESC')}
            </Button>
          )}
        </div>
      </div>

      {searchMode && (
        <p
          className="mb-2 text-xs text-[var(--color-text-secondary)]"
          data-testid="items-search-note"
        >
          {t('ITEMS.SEARCH_NOTE')}
        </p>
      )}

      <div
        onDragOver={(event) => {
          if (acceptsDrop(event)) event.preventDefault();
        }}
        onDrop={(event) => handleDrop(event, null)}
        data-testid="items-dropzone"
      >
        {isInitialLoading ? (
          <div data-testid="items-loading">
            <CardConfigProvider
              screenContext="collection-detail"
              sizeMode="fixed"
              fixedConfig={{ aspectRatio: 'landscape' }}
            >
              <CardGridSkeleton count={8} />
            </CardConfigProvider>
            <span className="sr-only">
              <Spinner /> {t('LOADING')}
            </span>
          </div>
        ) : active.isError ? (
          <div
            role="alert"
            className="flex flex-col items-center gap-2 py-10 text-center"
            data-testid="items-error"
          >
            <p className="text-sm text-[var(--color-danger)]">{t('ITEMS.LOAD_ERROR')}</p>
            <Button variant="secondary" size="sm" onPress={() => void active.refetch()}>
              {t('common:ACTIONS.RETRY')}
            </Button>
          </div>
        ) : isEmpty ? (
          <div
            className="py-10 text-center text-sm text-[var(--color-text-secondary)]"
            data-testid="items-empty"
          >
            {searchMode ? (
              <p>{t('ITEMS.NO_MATCH')}</p>
            ) : (
              <>
                <p>{hasRules ? t('DETAIL.EMPTY_SMART') : t('DETAIL.EMPTY_MANUAL')}</p>
                {canContribute && (
                  <Link
                    to="/assets"
                    className="mt-2 inline-block text-[var(--color-primary)] hover:underline"
                  >
                    {t('ITEMS.BROWSE_ASSETS')}
                  </Link>
                )}
              </>
            )}
          </div>
        ) : (
          <CardConfigProvider
            screenContext="collection-detail"
            sizeMode="fixed"
            fixedConfig={{ aspectRatio: 'landscape' }}
          >
            <VirtualCardGrid<GridItem>
              aria-label={t('ITEMS.GRID_LABEL', { name: collection.name })}
              items={items}
              hasNextPage={Boolean(active.hasNextPage)}
              isFetchingNextPage={active.isFetchingNextPage}
              onLoadMore={() => void active.fetchNextPage()}
              onOpen={onOpen}
              selectionController={selection.controller}
              uniformRowHeight={({ columnWidth }) => (columnWidth * 9) / 16 + ITEM_CARD_CHROME}
              renderCard={(item, onPress) => (
                <ItemCard
                  item={item}
                  collection={collection}
                  actionCollection={searchMode ? undefined : summary}
                  isHydrating={isHydrating}
                  isSelected={selection.selected.has(item.id)}
                  canRemove={canContribute && item.source === 'list'}
                  canReorder={canReorder}
                  removing={removingKeys.has(item.refKey)}
                  onPress={(event) => onPress(event)}
                  onToggleSelect={() => selection.toggle(item.id)}
                  onRemove={() => void removeKeys([item.refKey])}
                  onStep={(step) =>
                    reorder(item.refKey, stepNeighbours(orderedKeys, item.refKey, step))
                  }
                  onDragStart={onCardDragStart(item)}
                  onDropOn={(event) => handleDrop(event, item)}
                />
              )}
            />
          </CardConfigProvider>
        )}
      </div>

      {hasRules && items.length > 0 && !searchMode && (
        <p className="mt-3 text-xs text-[var(--color-text-secondary)]">
          {t('DETAIL.REMOVE_IS_STICKY')}
        </p>
      )}

      <BulkSelectionBar
        count={selection.selected.size}
        canRemove={canContribute && !searchMode}
        canCopy={selectedRefs.length > 0}
        isRemoving={removeItems.isPending}
        actionCollection={searchMode ? undefined : summary}
        selection={[...selection.selected]}
        onRemove={() => void removeKeys([...selection.selected])}
        onCopy={() => setCopyOpen(true)}
        onClear={selection.clear}
      />

      <AddToCollectionDialog
        isOpen={copyOpen}
        onClose={() => setCopyOpen(false)}
        items={selectedRefs}
      />
    </section>
  );
}
