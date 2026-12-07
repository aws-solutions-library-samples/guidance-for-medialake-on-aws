import { createFileRoute, Link } from '@tanstack/react-router';
import { getEntityTrashRetentionDays } from '@/config/awsConfig';
import { clsx } from 'clsx';
import { ArrowLeft, Plus, Trash2 } from 'lucide-react';
import { Button } from '@/shared/components/ui/primitives';
import { z } from 'zod';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { FeatureErrorBoundary } from '@/shared/components/errors/FeatureErrorBoundary';
import {
  EntityActionsProvider,
  EntitiesGridSkeleton,
  EntityToolbar,
  EntityFilterModal,
  CreateEntityDialog,
  useInfiniteEntities,
  useEntityFacets,
  useEntityTypes,
  usePrefetchResolvedViews,
  useDeleteEntity,
  useEntityFilters,
  useEntitySort,
  useEntitiesActions,
  useSelectedEntityIds,
  useEntitySelectionActions,
  useIsEntitySelectionLocked,
  useEntityRangeSelectionController,
  type EntityTypeOption,
} from '@/features/entities';
import { useEntityActionsContext } from '@/features/entities/contexts';
import { entitySortParam, lifecycleStateParam } from '@/features/entities/model/entitySort';
import { duplicateNameEntityIds } from '@/features/entities/model/entityGroups';
import { useEntityListCardRenderer } from '@/features/entities/components/EntityListCard';
import { useEntityIdentityResolver } from '@/features/entities/view-renderer/identity';
import type { Entity } from '@/features/entities/types';
import { CardConfigProvider } from '@/shared/components/cards/context/CardConfigContext';
import { VirtualCardGrid } from '@/shared/components/cards/grid/VirtualCardGrid';
import { useGroupBy } from '@/stores/cardPreferencesStore';
import {
  EntityTypeGroups,
  LoadedEntityTypeGroups,
} from '@/features/entities/components/EntityTypeGroups';
import { useI18n } from '@/i18n';
import { RequirePermission, usePermission } from '@/authorization';
import { confirm } from '@/shared/components/feedback';
import { trashConfirmOptions } from '@/features/entities/model/trashConfirm';
import { useTrashedToast } from '@/features/entities/components/useTrashedToast';
import {
  cleanFieldFilters,
  fieldFilterSearch,
  sameFieldFilters,
} from '@/features/entities/model/fieldFilterUrl';
import { toast } from '@/shared/components/ui/primitives';
import { useAuthUser } from '@/features/auth';
import { useAssetBinActions, entityToBinItem } from '@/features/asset-bin';
import { EntityTrashView } from '@/features/entities/components/EntityTrashView';
import { EntitiesSearchUnavailable } from '@/features/entities/components/EntitiesSearchUnavailable';
import { isSearchUnavailable } from '@/features/entities/api/lifecycle';
import { Input } from '@/shared/components/ui/primitives';

const EMPTY_ENTITY_TYPES: EntityTypeOption[] = [];

// Search params schema. `type` is a free-form entity-type slug (system or
// tenant-authored), so it is a plain string rather than a fixed enum.
const entitiesSearchSchema = z.object({
  type: z.string().optional(),
  /** Metadata field filters for the one selected type: `{"country": ["France"]}`. */
  fields: z.record(z.string(), z.array(z.string())).optional().catch(undefined),
  /** `trash` shows Trash instead of the browse grid. */
  view: z.enum(['trash']).optional().catch(undefined),
});

export const Route = createFileRoute('/_layout/metadata/entities/')({
  validateSearch: entitiesSearchSchema,
  component: EntitiesPage,
});

// Filter entities by the non-search facets (status, origin, type, asset count).
// Free-text search is handled server-side (OpenSearch via `q`), so it is
// intentionally NOT re-applied here — otherwise external-id-only matches
// returned by the server would be dropped by a client substring check.
function filterEntities(
  entities: Entity[],
  filters: ReturnType<typeof useEntityFilters>
): Entity[] {
  return entities.filter((entity) => {
    // Entity type filter
    if (filters.entityTypes.length > 0) {
      if (!filters.entityTypes.includes(entity.entityTypeId)) {
        return false;
      }
    }

    // Status filter
    if (filters.status.length > 0) {
      if (!(filters.status as readonly string[]).includes(entity.status)) {
        return false;
      }
    }

    // Origin filter
    if (filters.origin.length > 0) {
      if (entity.origin && !filters.origin.includes(entity.origin)) {
        return false;
      }
    }

    // Identity facets. Applied here AND sent to the
    // server: the server can filter before paginating, which is the only place
    // the lifecycle default can be applied without returning short pages, while
    // this pass keeps the rendered list consistent with the selection when the
    // response was already cached.
    if (filters.identityKinds.length > 0) {
      if (!entity.identityKind || !filters.identityKinds.includes(entity.identityKind)) {
        return false;
      }
    }

    if (filters.verificationStates.length > 0) {
      if (
        !entity.verificationState ||
        !filters.verificationStates.includes(entity.verificationState)
      ) {
        return false;
      }
    }

    // An entity with no lifecycle state at all is not a draft and is not merged,
    // so it stays visible. Filtering it out would hide every location.
    if (filters.lifecycleStates.length > 0 && entity.lifecycleState) {
      if (!filters.lifecycleStates.includes(entity.lifecycleState)) {
        return false;
      }
    }

    // Asset count filter
    if (filters.minAssetCount !== undefined && entity.assetCount < filters.minAssetCount) {
      return false;
    }
    if (filters.maxAssetCount !== undefined && entity.assetCount > filters.maxAssetCount) {
      return false;
    }

    return true;
  });
}

function EntitiesPageContent() {
  const filters = useEntityFilters();
  const sort = useEntitySort();
  const { toggleEntityType, setFilters } = useEntitiesActions();
  const { type: urlTypeFilter, fields: urlFields } = Route.useSearch();
  const navigate = Route.useNavigate();
  const { t } = useI18n(['entities', 'common']);
  const { can } = usePermission();
  const tenantId = useAuthUser()?.tenantId ?? '';
  const groupBy = useGroupBy();
  const canCreateEntity = can('create', 'Entity');
  const selectedEntityIds = useSelectedEntityIds();
  const entitySelectionActions = useEntitySelectionActions();
  const isEntitySelectionLocked = useIsEntitySelectionLocked();
  const entitySelectionController = useEntityRangeSelectionController<Entity>();
  const selectedEntityIdSet = useMemo(() => new Set(selectedEntityIds), [selectedEntityIds]);
  const setEntitySelected = useCallback(
    (entityId: string, selected: boolean) => {
      if (isEntitySelectionLocked) return;
      if (selected) entitySelectionActions.add([entityId]);
      else entitySelectionActions.remove([entityId]);
    },
    [entitySelectionActions, isEntitySelectionLocked]
  );
  const [isCreateOpen, setIsCreateOpen] = useState(false);
  const { onEntityClick } = useEntityActionsContext();

  useEffect(
    () => () => {
      entitySelectionActions.clear();
    },
    [entitySelectionActions]
  );

  // A `?type=` deep link (entity-types settings, old section "View all" links)
  // lands as the same selection the toolbar's type filter writes, so it shows
  // up as a removable chip instead of an invisible server-side constraint.
  useEffect(() => {
    if (urlTypeFilter && !filters.entityTypes.includes(urlTypeFilter)) {
      toggleEntityType(urlTypeFilter);
    }
    // Field filters in the link come after the type (changing the type clears them).
    const seeded = cleanFieldFilters(urlFields);
    if (urlTypeFilter && Object.keys(seeded).length) setFilters({ fields: seeded });
    // Deliberately keyed on the URL param only: this seeds the filter once per
    // navigation; the user unchecking the type afterwards must stick.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [urlTypeFilter]);

  // Debounce the search box before hitting the server-side search path so we
  // issue one request per pause, not one per keystroke.
  const [debouncedSearch, setDebouncedSearch] = useState('');
  useEffect(() => {
    const timer = setTimeout(() => setDebouncedSearch(filters.search.trim()), 300);
    return () => clearTimeout(timer);
  }, [filters.search]);

  // Server-side filters. Single-select on the wire because the API takes one
  // value per identity axis; the multi-select UI stays useful because the
  // client pass narrows further. Sending nothing when several are picked keeps
  // the server's answer a superset of what the user asked for, never a subset.
  const typeParam = filters.entityTypes.length === 1 ? filters.entityTypes[0] : undefined;
  const identityKindParam =
    filters.identityKinds.length === 1 ? filters.identityKinds[0] : undefined;
  const verificationStateParam =
    filters.verificationStates.length === 1 ? filters.verificationStates[0] : undefined;
  // Omitting `lifecycleState` lets the server apply its own default (exclude
  // draft + merged), which is what we want until the user changes the selection.
  const lifecycleParam = useMemo(
    () => lifecycleStateParam(filters.lifecycleStates),
    [filters.lifecycleStates]
  );

  // The server orders every page; a field query is valid only with one type, and the
  // store drops it when the selection changes.
  const sortParam = entitySortParam(sort);
  const fieldsParam =
    typeParam && Object.keys(filters.fields).length > 0 ? filters.fields : undefined;

  // Keep the URL in step with the type and field selection, so a reload or a shared link
  // shows the same filtered list. Written only on a change after the first render, so the
  // URL's own values are not erased before they have seeded the store.
  const lastWritten = useRef<{ type?: string; fields?: Record<string, string[]> } | null>(null);
  useEffect(() => {
    const next = fieldFilterSearch(typeParam, filters.fields);
    const previous = lastWritten.current;
    lastWritten.current = next;
    if (previous === null) return;
    if (previous.type === next.type && sameFieldFilters(previous.fields, next.fields)) return;
    void navigate({
      search: (prev) => ({ ...prev, type: next.type, fields: next.fields }),
      replace: true,
    });
  }, [typeParam, filters.fields, navigate]);

  const hasNonTypeFilters =
    fieldsParam !== undefined ||
    filters.status.length > 0 ||
    filters.origin.length > 0 ||
    filters.identityKinds.length > 0 ||
    filters.verificationStates.length > 0 ||
    lifecycleParam !== undefined ||
    Boolean(filters.dateRange?.start || filters.dateRange?.end) ||
    filters.minAssetCount !== undefined ||
    filters.maxAssetCount !== undefined;
  const groupedBrowseRequested = groupBy === 'type' && debouncedSearch === '';

  // Catalog and counts share the tenant-qualified entries warmed by AppLayout.
  // Cached values stay rendered while page entry always revalidates them.
  const typesQuery = useEntityTypes({
    tenantId,
    refetchOnMount: 'always',
  });
  const entityTypes = typesQuery.data ?? EMPTY_ENTITY_TYPES;
  const facetsQuery = useEntityFacets({ tenantId, refetchOnMount: 'always' });
  const groupedMetadataUnavailable =
    (typesQuery.isError && typesQuery.data === undefined) ||
    (facetsQuery.isError && facetsQuery.data === undefined);
  const groupedBrowse =
    groupedBrowseRequested && typesQuery.data !== undefined && facetsQuery.data !== undefined;
  const groupedUsesGlobalRows = groupedBrowse && hasNonTypeFilters;
  const needsGlobalRows =
    !groupedBrowseRequested || groupedUsesGlobalRows || groupedMetadataUnavailable;

  // Free-text search and metadata-failure fallback use the established global
  // stream. Non-type filters also use it, but regroup the loaded rows so stale
  // default facet totals are never presented as filtered totals.
  const {
    data,
    isLoading: entitiesLoading,
    hasNextPage,
    isFetchingNextPage,
    fetchNextPage,
    error: entitiesError,
    refetch: refetchEntities,
  } = useInfiniteEntities(
    {
      ...(typeParam ? { type: typeParam } : {}),
      ...(debouncedSearch ? { q: debouncedSearch } : {}),
      ...(identityKindParam ? { identityKind: identityKindParam } : {}),
      ...(verificationStateParam ? { verificationState: verificationStateParam } : {}),
      ...(lifecycleParam ? { lifecycleState: lifecycleParam } : {}),
      ...(fieldsParam ? { fields: fieldsParam } : {}),
      sort: sortParam,
    },
    { enabled: needsGlobalRows, tenantId }
  );
  // An unanswerable search index (503) is not "no entities": say so inline and offer Retry,
  // keeping the toolbar, filters and view controls usable.
  const searchUnavailable = needsGlobalRows && isSearchUnavailable(entitiesError);
  const entities = useMemo(() => data?.pages.flatMap((page) => page.entities) ?? [], [data]);
  const handleLoadMore = useCallback(() => void fetchNextPage(), [fetchNextPage]);

  // Warm the type-scoped resolved-view cache while the user is on the list, so
  // the first click into any entity renders from cache instead of showing the
  // neutral "Loading" shell while its view definition resolves. One prefetch per
  // catalog type; `prefetchQuery` no-ops when the entry is already fresh.
  usePrefetchResolvedViews(useMemo(() => entityTypes.map((et) => et.id), [entityTypes]));

  // ONE catalog subscription for the whole grid rather than one per card.
  const identityFor = useEntityIdentityResolver();

  /*
    BOTH reads gate the surface, not just the entities one. The catalog supplies every card's
    Presentation Block, tint and label — a catalog that has not arrived yet means humanized-slug
    chips and no summary columns. That is not a loading state, it is a wrong page that then
    rearranges itself. Waiting for both is what makes the skeleton honest.
  */
  const groupedMetadataPending =
    groupedBrowseRequested &&
    !groupedMetadataUnavailable &&
    (typesQuery.data === undefined || facetsQuery.data === undefined);
  const isLoading = groupedMetadataPending || (needsGlobalRows && entitiesLoading);

  // The server sorted the pages (`sort`); the client pass only applies the filters the
  // API does not take (status, origin, dates, asset counts), which keeps that order.
  const typeLabels = useMemo(
    () => new Map(entityTypes.map((et) => [et.id, et.displayName])),
    [entityTypes]
  );
  const visibleEntities = useMemo(() => filterEntities(entities, filters), [entities, filters]);
  const typeLabelFor = useCallback((slug: string) => typeLabels.get(slug) ?? slug, [typeLabels]);
  const loadedEntityTypeGroups = useMemo(() => {
    const rowsByType = new Map<string, Entity[]>();
    for (const entity of visibleEntities) {
      const rows = rowsByType.get(entity.entityTypeId);
      if (rows) rows.push(entity);
      else rowsByType.set(entity.entityTypeId, [entity]);
    }

    const knownTypeIds = new Set(entityTypes.map((type) => type.id));
    const catalogOrdered = entityTypes.flatMap((type) => {
      const rows = rowsByType.get(type.id);
      return rows?.length ? [{ slug: type.id, label: type.pluralDisplayName, entities: rows }] : [];
    });
    const uncatalogued = [...rowsByType.entries()]
      .filter(([slug]) => !knownTypeIds.has(slug))
      .map(([slug, rows]) => ({ slug, label: typeLabelFor(slug), entities: rows }))
      .sort((left, right) => left.label.localeCompare(right.label));
    return [...catalogOrdered, ...uncatalogued];
  }, [entityTypes, typeLabelFor, visibleEntities]);
  const groupedFilters = useMemo(
    () => ({
      ...(identityKindParam ? { identityKind: identityKindParam } : {}),
      ...(verificationStateParam ? { verificationState: verificationStateParam } : {}),
      ...(lifecycleParam ? { lifecycleState: lifecycleParam } : {}),
      sort: sortParam,
    }),
    [identityKindParam, lifecycleParam, sortParam, verificationStateParam]
  );
  const entityTypeGroups = useMemo(() => {
    const counts = new Map(
      (facetsQuery.data?.byType ?? []).map((facet) => [facet.entityTypeId, facet.count])
    );
    return entityTypes
      .filter(
        (type) =>
          (counts.get(type.id) ?? 0) > 0 &&
          (filters.entityTypes.length === 0 || filters.entityTypes.includes(type.id))
      )
      .map((type) => ({
        slug: type.id,
        label: type.pluralDisplayName,
        count: counts.get(type.id) ?? 0,
      }));
  }, [entityTypes, facetsQuery.data, filters.entityTypes]);
  const transformGroupedEntities = useCallback(
    (loaded: Entity[]) => filterEntities(loaded, filters),
    [filters]
  );
  const [groupedResult, setGroupedResult] = useState<{
    tenantId: string;
    entities: Entity[];
  }>({ tenantId: '', entities: [] });
  const groupedEntities = groupedResult.tenantId === tenantId ? groupedResult.entities : [];
  const handleGroupedEntitiesChange = useCallback(
    (nextEntities: Entity[]) => setGroupedResult({ tenantId, entities: nextEntities }),
    [tenantId]
  );
  const renderedEntities = groupedBrowse ? groupedEntities : visibleEntities;
  const renderedEntityIds = useMemo(
    () => renderedEntities.map((entity) => entity.id),
    [renderedEntities]
  );
  useEffect(() => {
    entitySelectionActions.reconcile(renderedEntityIds);
  }, [entitySelectionActions, renderedEntityIds]);

  // Selecting entity cards feeds the shared bin automatically, mirroring the
  // asset showcase: every id that is NEW to the selection is appended once as a
  // typed entity resource. Deselecting, filtering, reconciliation and unmount
  // never remove bin items — the bin is the user's working set, not a mirror
  // of the current selection.
  const { addItems } = useAssetBinActions();
  const prevSelectedRef = useRef<ReadonlySet<string>>(new Set());
  useEffect(() => {
    const prev = prevSelectedRef.current;
    prevSelectedRef.current = new Set(selectedEntityIds);
    const newIds = selectedEntityIds.filter((id) => !prev.has(id));
    if (newIds.length === 0) return;
    const byId = new Map(renderedEntities.map((entity) => [entity.id, entity]));
    const toAdd = newIds.flatMap((id) => {
      const entity = byId.get(id);
      return entity ? [entityToBinItem(entity)] : [];
    });
    if (toAdd.length > 0) addItems(toAdd);
  }, [selectedEntityIds, renderedEntities, addItems]);

  const totalCount = groupedBrowse
    ? groupedUsesGlobalRows
      ? visibleEntities.length
      : filters.entityTypes.length > 0
        ? entityTypeGroups.reduce((total, group) => total + group.count, 0)
        : (facetsQuery.data?.total ?? 0)
    : visibleEntities.length;
  const duplicateEntityIds = useMemo(
    () => duplicateNameEntityIds(visibleEntities),
    [visibleEntities]
  );

  // ONE card factory for both layouts (flat virtual grid / grouped sections), shared with
  // the search results page, so neither a mode flip nor a page change alters what a card shows.
  const renderEntityCard = useEntityListCardRenderer('browse', renderedEntityIds);
  const renderFlatEntityCard = useCallback(
    (entity: Entity, onPress: Parameters<typeof renderEntityCard>[1]) =>
      renderEntityCard(entity, onPress, {
        possibleDuplicate: duplicateEntityIds.has(entity.id),
        selectable: true,
        isSelected: selectedEntityIdSet.has(entity.id),
        isSelectionDisabled: isEntitySelectionLocked,
        onSelectionChange: (selected) => setEntitySelected(entity.id, selected),
      }),
    [
      renderEntityCard,
      duplicateEntityIds,
      selectedEntityIdSet,
      isEntitySelectionLocked,
      setEntitySelected,
    ]
  );

  const visibleTypeIds = useMemo(
    () =>
      groupedBrowse
        ? (groupedUsesGlobalRows ? loadedEntityTypeGroups : entityTypeGroups).map(
            (group) => group.slug
          )
        : [...new Set(visibleEntities.map((entity) => entity.entityTypeId))],
    [
      entityTypeGroups,
      groupedBrowse,
      groupedUsesGlobalRows,
      loadedEntityTypeGroups,
      visibleEntities,
    ]
  );
  const fieldGroups = useMemo(
    () => visibleTypeIds.map((typeId) => ({ typeId, identity: identityFor(typeId) })),
    [visibleTypeIds, identityFor]
  );
  const groupedRefreshFailed = groupedBrowse && (typesQuery.isError || facetsQuery.isError);
  const hasMoreLoadedResults = (!groupedBrowse || groupedUsesGlobalRows) && Boolean(hasNextPage);
  const showResultSurface = totalCount > 0 || (groupedUsesGlobalRows && Boolean(hasNextPage));

  return (
    <div className="w-full animate-fade-in-up space-y-4">
      {/*
        Page header — the same block `/assets` and `/collections` use: title and subtitle on
        the left, the page's ONE primary action top-right. `Add` sits here rather than in the
        toolbar because a primary action beside the title is findable without reading a row of
        secondary controls, and it keeps the toolbar a single register (narrow / adjust).
      */}
      <div className="flex items-start gap-2" data-onboarding="entities-header">
        <div className="min-w-0 flex-1 space-y-1">
          <h1 className="text-3xl font-bold text-text md:text-4xl">{t('TITLE')}</h1>
          <p className="text-base text-text-secondary md:text-lg">
            {t('SUBTITLE')}
            {/* The COUNT is not here any more — it lives beside the search box, which is the
                control that changes it. Concatenated onto this sentence it rendered as
                "…and locations1 entity". */}
            {filters.search && (
              <span className="text-text-secondary">
                {' '}
                {t('MATCHING', { query: filters.search })}
              </span>
            )}
          </p>
        </div>
        {can('restore', 'Entity') && (
          <Link
            to="/metadata/entities"
            search={(prev) => ({ ...prev, view: 'trash' as const })}
            className="inline-flex shrink-0 items-center gap-1 rounded-md px-2 py-1 text-sm text-text-secondary hover:bg-[var(--surface-hover)]"
            data-testid="entity-trash-link"
          >
            <Trash2 aria-hidden="true" className="h-4 w-4" />
            {t('TRASH.TITLE')}
          </Link>
        )}
        {canCreateEntity && (
          <Button
            variant="primary"
            size="sm"
            className="shrink-0"
            onPress={() => setIsCreateOpen(true)}
            data-testid="entity-add"
            data-onboarding="entities-add"
          >
            <Plus className="mr-1 h-4 w-4" />
            {t('common:ACTIONS.ADD')}
          </Button>
        )}
      </div>

      {/* ONE control row: search + count, then the filter and view dropdowns. */}
      <EntityToolbar
        fieldGroups={fieldGroups}
        resultCount={isLoading ? undefined : totalCount}
        hasMoreResults={hasMoreLoadedResults}
      />

      {groupedRefreshFailed && (
        <div
          className="flex items-center justify-between gap-3 rounded-lg border border-[var(--surface-border)] px-3 py-2 text-sm text-text-secondary"
          role="alert"
        >
          <span>{t('GROUPS.REFRESH_FAILED')}</span>
          <Button
            variant="ghost"
            size="sm"
            onPress={() => {
              if (typesQuery.isError) void typesQuery.refetch();
              if (facetsQuery.isError) void facetsQuery.refetch();
            }}
          >
            {t('common:ACTIONS.RETRY')}
          </Button>
        </div>
      )}

      {searchUnavailable && (
        <EntitiesSearchUnavailable error={entitiesError} onRetry={() => void refetchEntities()} />
      )}

      {/* Flat entity card grid (virtualized, infinite scroll) */}
      {isLoading && (
        <>
          {/* Announced ONCE as text; the shapes below are decoration. The skeleton mirrors
              the grid's columns and the card's own media aspect, so the page does not
              reflow the moment data lands. */}
          <p className="sr-only" role="status">
            {t('LOADING')}
          </p>
          <EntitiesGridSkeleton />
        </>
      )}

      {!isLoading && showResultSurface && (
        <CardConfigProvider
          screenContext="entities"
          // `user-adjustable`, so this grid reads the SAME `cardPreferencesStore` the asset
          // grid does and the Appearance dropdown in the control bar above actually moves it.
          // `fixed` was right while the card had no such control; keeping it now would leave
          // the dropdown a decoration. Card size, aspect, thumbnail scale and the metadata
          // toggle all flow from here.
          sizeMode="user-adjustable"
        >
          {groupedBrowse ? (
            groupedUsesGlobalRows ? (
              <LoadedEntityTypeGroups
                key={`loaded-${tenantId}`}
                groups={loadedEntityTypeGroups}
                renderCard={(entity, onPress, possibleDuplicate) =>
                  renderEntityCard(entity, onPress, {
                    showTypeChip: false,
                    possibleDuplicate,
                    selectable: true,
                    isSelected: selectedEntityIdSet.has(entity.id),
                    isSelectionDisabled: isEntitySelectionLocked,
                    onSelectionChange: (selected) => setEntitySelected(entity.id, selected),
                  })
                }
                onOpen={(entity) => onEntityClick?.(entity)}
                selectionController={entitySelectionController}
                hasNextPage={Boolean(hasNextPage)}
                isFetchingNextPage={isFetchingNextPage}
                onLoadMore={handleLoadMore}
                onRenderedEntitiesChange={handleGroupedEntitiesChange}
              />
            ) : (
              <EntityTypeGroups
                key={`paged-${tenantId}`}
                tenantId={tenantId}
                groups={entityTypeGroups}
                filters={groupedFilters}
                transformEntities={transformGroupedEntities}
                renderCard={(entity, onPress, possibleDuplicate) =>
                  renderEntityCard(entity, onPress, {
                    showTypeChip: false,
                    possibleDuplicate,
                    selectable: true,
                    isSelected: selectedEntityIdSet.has(entity.id),
                    isSelectionDisabled: isEntitySelectionLocked,
                    onSelectionChange: (selected) => setEntitySelected(entity.id, selected),
                  })
                }
                onOpen={(entity) => onEntityClick?.(entity)}
                selectionController={entitySelectionController}
                onRenderedEntitiesChange={handleGroupedEntitiesChange}
              />
            )
          ) : (
            <VirtualCardGrid
              items={visibleEntities}
              aria-label={t('TITLE')}
              hasNextPage={hasNextPage}
              isFetchingNextPage={isFetchingNextPage}
              onLoadMore={handleLoadMore}
              onOpen={(entity) => onEntityClick?.(entity)}
              selectionController={entitySelectionController}
              renderCard={renderFlatEntityCard}
            />
          )}
        </CardConfigProvider>
      )}

      {/* Empty State */}
      {!isLoading && !showResultSurface && !searchUnavailable && (
        <div className="animate-fade-in text-center py-12">
          <div
            className={clsx(
              'surface-backdrop surface-noise border rounded-2xl p-8',
              'bg-[var(--surface-bg)] border-[var(--surface-border)]'
            )}
          >
            <p className="text-lg text-text-secondary">{t('EMPTY')}</p>
            <p className="text-sm text-text-secondary mt-2">{t('EMPTY_HINT')}</p>
          </div>
        </div>
      )}

      {/* Filter Modal */}
      <EntityFilterModal />

      {/* Create Entity Dialog */}
      {isCreateOpen && <CreateEntityDialog isOpen onClose={() => setIsCreateOpen(false)} />}
    </div>
  );
}

function EntitiesPage() {
  // Gated on the subject it lists, for the same reason as the detail route: the
  // `/metadata` layout's old subtree-wide `Setting` gate denied entities to any role
  // without a Setting capability, contradicting both the API and the RBAC matrix.
  return (
    <RequirePermission action="read" subject="Entity">
      <EntitiesPageBody />
    </RequirePermission>
  );
}

function EntitiesPageBody() {
  const { can } = usePermission();
  const canDeleteEntity = can('delete', 'Entity');
  const deleteEntity = useDeleteEntity();
  const showTrashed = useTrashedToast();
  const { t } = useI18n(['entities', 'common']);
  const { view } = Route.useSearch();

  // Real delete for the card action: confirm → move to Trash → toast. The list
  // is invalidated by the mutation, so the entity drops out of browse.
  const handleDelete = async (entityId: string, name?: string) => {
    const confirmed = await confirm(trashConfirmOptions(t, name, getEntityTrashRetentionDays()));
    if (!confirmed) return;
    deleteEntity.mutate(entityId, {
      onSuccess: () => showTrashed({ id: entityId, name }),
      onError: () => toast.error(t('DELETE.ERROR')),
    });
  };

  // Viewers do not see Trash: listing it needs `entities:restore`.
  if (view === 'trash' && can('restore', 'Entity')) {
    return (
      <FeatureErrorBoundary feature="Entities">
        <EntitiesTrashPage />
      </FeatureErrorBoundary>
    );
  }

  return (
    <FeatureErrorBoundary feature="Entities">
      <EntityActionsProvider canDelete={canDeleteEntity} onDeleteOverride={handleDelete}>
        <EntitiesPageContent />
      </EntityActionsProvider>
    </FeatureErrorBoundary>
  );
}

const EMPTY_TYPE_SELECTION: readonly string[] = [];

function EntitiesTrashPage() {
  const { t } = useI18n(['entities', 'common']);
  const filters = useEntityFilters();
  const [search, setSearch] = useState(filters.search ?? '');
  const tenantId = useAuthUser()?.tenantId ?? '';
  const typesQuery = useEntityTypes({ tenantId });
  const types = typesQuery.data ?? EMPTY_ENTITY_TYPES;
  const typeLabel = useCallback(
    (id: string) => types.find((type) => type.id === id)?.displayName ?? id,
    [types]
  );
  return (
    <div className="w-full animate-fade-in-up space-y-4">
      {/* Stacked on a phone: side by side, the search field overlapped the back link and
          title and squeezed the subtitle to one word per line. */}
      <div className="flex flex-col gap-2 sm:flex-row sm:items-start">
        <div className="min-w-0 flex-1 space-y-1">
          <Link
            to="/metadata/entities"
            search={(prev) => ({ ...prev, view: undefined })}
            className="inline-flex items-center gap-1 text-sm text-text-secondary hover:underline"
          >
            <ArrowLeft aria-hidden="true" className="h-4 w-4" />
            {t('TITLE')}
          </Link>
          <h1 className="text-3xl font-bold text-text md:text-4xl">{t('TRASH.TITLE')}</h1>
          <p className="text-base text-text-secondary">{t('TRASH.SUBTITLE')}</p>
        </div>
        <Input
          aria-label={t('TRASH.SEARCH')}
          placeholder={t('TRASH.SEARCH')}
          value={search}
          onChange={setSearch}
          className="w-full sm:w-64"
        />
      </div>
      {/* Every type: Trash has no type control, so the browse page's type selection would
          hide rows here with nothing on screen to say so. */}
      <EntityTrashView entityTypes={EMPTY_TYPE_SELECTION} search={search} typeLabel={typeLabel} />
    </div>
  );
}
