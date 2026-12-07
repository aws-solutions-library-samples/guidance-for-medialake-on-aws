/**
 * Independently paged entity-type sections in ordinary document flow.
 *
 * Each section owns one tenant-and-type cursor. The first two sections load
 * eagerly; later sections begin near AppLayout's scroll viewport. Plain CSS
 * grids plus content-visibility avoid competing stacked virtualizers.
 */

import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from 'react';
import type { PressEvent } from 'react-aria';
import { ChevronDown } from 'lucide-react';
import { clsx } from 'clsx';
import { Button, Spinner } from '@/shared/components/ui/primitives';
import { useCardConfig } from '@/shared/components/cards/context/CardConfigContext';
import { useGridColumns } from '@/shared/components/cards/grid/useGridColumns';
import { GRID_GAP, MIN_COLUMN_WIDTHS } from '@/shared/components/cards/grid/constants';
import {
  useCardPressHandler,
  type CardSelectionController,
} from '@/shared/components/cards/grid/useRangeSelection';
import {
  getIntersectionRoot,
  useAppScrollElement,
} from '@/shared/components/layout/AppScrollContext';
import { useI18n } from '@/i18n';
import { ENTITY_GROUP_PAGE_SIZE, useInfiniteEntitiesByType, type EntityListFilters } from '../api';
import { duplicateNameEntityIds } from '../model/entityGroups';
import { IN_VIEW_ROOT_MARGIN, useInView } from '../view-renderer/useInView';
import type { Entity } from '../types';

export interface EntityTypeGroupDefinition {
  slug: string;
  label: string;
  count: number;
}

export interface EntityTypeGroupsProps {
  tenantId: string;
  groups: EntityTypeGroupDefinition[];
  filters?: Omit<EntityListFilters, 'type' | 'q'>;
  transformEntities?: (entities: Entity[]) => Entity[];
  renderCard: (
    entity: Entity,
    onPress: (event: PressEvent) => void,
    possibleDuplicate: boolean
  ) => ReactNode;
  onOpen?: (entity: Entity) => void;
  selectionController?: CardSelectionController<Entity>;
  onRenderedEntitiesChange?: (entities: Entity[]) => void;
}

export function EntityTypeGroups({
  tenantId,
  groups,
  filters = {},
  transformEntities = (entities) => entities,
  renderCard,
  onOpen,
  selectionController,
  onRenderedEntitiesChange,
}: EntityTypeGroupsProps) {
  const [collapsedSlugs, setCollapsedSlugs] = useState<ReadonlySet<string>>(new Set());
  const [rowsBySlug, setRowsBySlug] = useState<Readonly<Record<string, Entity[]>>>({});
  const [laidOutEagerSlugs, setLaidOutEagerSlugs] = useState<ReadonlySet<string>>(new Set());
  const eagerSlugs = useMemo(() => groups.slice(0, 2).map((group) => group.slug), [groups]);
  const deferredObserversEnabled = eagerSlugs.every((slug) => laidOutEagerSlugs.has(slug));

  const handleEagerSettled = useCallback((slug: string) => {
    setLaidOutEagerSlugs((previous) => {
      if (previous.has(slug)) return previous;
      const next = new Set(previous);
      next.add(slug);
      return next;
    });
  }, []);

  const toggleCollapsed = useCallback((slug: string) => {
    setCollapsedSlugs((previous) => {
      const next = new Set(previous);
      if (next.has(slug)) next.delete(slug);
      else next.add(slug);
      return next;
    });
  }, []);

  const handleRowsChange = useCallback((slug: string, rows: Entity[]) => {
    setRowsBySlug((previous) => {
      const current = previous[slug];
      const unchanged =
        current?.length === rows.length && current.every((row, index) => row === rows[index]);
      return unchanged ? previous : { ...previous, [slug]: rows };
    });
  }, []);

  const renderedEntities = useMemo(
    () =>
      groups.flatMap((group) =>
        collapsedSlugs.has(group.slug) ? [] : (rowsBySlug[group.slug] ?? [])
      ),
    [collapsedSlugs, groups, rowsBySlug]
  );
  const orderedIds = useMemo(() => renderedEntities.map((entity) => entity.id), [renderedEntities]);
  const duplicateIds = useMemo(() => duplicateNameEntityIds(renderedEntities), [renderedEntities]);
  const handleItemPress = useCardPressHandler(orderedIds, onOpen, selectionController);

  useEffect(() => {
    onRenderedEntitiesChange?.(renderedEntities);
  }, [onRenderedEntitiesChange, renderedEntities]);

  const soleGroup = groups.length === 1;

  return (
    <div className="space-y-2" data-testid="entity-type-groups">
      {groups.map((group, index) => (
        <EntityTypeGroupSection
          key={group.slug}
          tenantId={tenantId}
          group={group}
          filters={filters}
          initialPageSize={soleGroup ? 50 : ENTITY_GROUP_PAGE_SIZE}
          eager={index < 2}
          observeApproach={index < 2 || deferredObserversEnabled}
          onEagerSettled={index < 2 ? handleEagerSettled : undefined}
          isCollapsed={collapsedSlugs.has(group.slug)}
          onToggle={() => toggleCollapsed(group.slug)}
          transformEntities={transformEntities}
          onRowsChange={handleRowsChange}
          renderCard={(entity, onPress) => renderCard(entity, onPress, duplicateIds.has(entity.id))}
          onItemPress={handleItemPress}
        />
      ))}
    </div>
  );
}

function EntityTypeGroupSection({
  tenantId,
  group,
  filters,
  initialPageSize,
  eager,
  observeApproach,
  onEagerSettled,
  isCollapsed,
  onToggle,
  transformEntities,
  onRowsChange,
  renderCard,
  onItemPress,
}: {
  tenantId: string;
  group: EntityTypeGroupDefinition;
  filters: Omit<EntityListFilters, 'type' | 'q'>;
  initialPageSize: 25 | 50;
  eager: boolean;
  observeApproach: boolean;
  onEagerSettled?: (slug: string) => void;
  isCollapsed: boolean;
  onToggle: () => void;
  transformEntities: (entities: Entity[]) => Entity[];
  onRowsChange: (slug: string, rows: Entity[]) => void;
  renderCard: (entity: Entity, onPress: (event: PressEvent) => void) => ReactNode;
  onItemPress: (entity: Entity, event: PressEvent) => void;
}) {
  const { t } = useI18n(['entities', 'common']);
  const { ref: approachRef, inView } = useInView<HTMLElement>({
    enabled: observeApproach && !eager && !isCollapsed,
  });
  const shouldFetch = eager || (observeApproach && inView);
  const query = useInfiniteEntitiesByType({
    tenantId,
    type: group.slug,
    filters,
    initialPageSize,
    enabled: shouldFetch && !isCollapsed,
  });
  const rows = useMemo(() => {
    const loaded = query.data?.pages.flatMap((page) => page.entities) ?? [];
    return transformEntities(loaded);
  }, [query.data, transformEntities]);

  useLayoutEffect(() => {
    onRowsChange(group.slug, rows);
  }, [group.slug, onRowsChange, rows]);

  useLayoutEffect(() => {
    if (eager && !query.isLoading) onEagerSettled?.(group.slug);
  }, [eager, group.slug, onEagerSettled, query.isLoading]);

  const contentId = `entity-type-group-${group.slug}`;
  const headingId = `${contentId}-heading`;
  const hasLoaded = query.data !== undefined;

  return (
    <section ref={approachRef} aria-labelledby={headingId}>
      <GroupDivider
        label={group.label}
        count={group.count}
        isCollapsed={isCollapsed}
        onToggle={onToggle}
        controlsId={contentId}
        headingId={headingId}
        testId={`entity-group-toggle-${group.slug}`}
      />

      {!isCollapsed && (
        <div
          id={contentId}
          style={{
            contentVisibility: 'auto',
            containIntrinsicSize: '1px 600px',
            // Keep deferred section headings from collapsing into one cluster.
            // Without a reserved approach lane, groups 3..N all intersect in the
            // same frame and defeat per-group lazy loading before any rows arrive.
            minHeight: !hasLoaded && !query.isError ? '600px' : undefined,
          }}
        >
          {query.isLoading && (
            <div
              className="flex items-center justify-center py-6"
              role="status"
              data-testid={`entity-group-loader-${group.slug}`}
            >
              <span className="sr-only">{t('LOADING')}</span>
              <Spinner />
            </div>
          )}

          {rows.length > 0 && (
            <GroupGrid id={`${contentId}-grid`} label={group.label} labelledBy={headingId}>
              {rows.map((entity) => (
                <div key={entity.id} role="listitem">
                  {renderCard(entity, (event) => onItemPress(entity, event))}
                </div>
              ))}
            </GroupGrid>
          )}

          {query.isError && (
            <div
              className="flex items-center justify-center gap-3 py-4 text-sm text-text-secondary"
              role="alert"
              data-testid={`entity-group-error-${group.slug}`}
            >
              <span>{t('VIEW_RENDERER.SECTION_LOAD_FAILED')}</span>
              <Button variant="ghost" size="sm" onPress={() => void query.refetch()}>
                {t('common:ACTIONS.RETRY')}
              </Button>
            </div>
          )}

          {hasLoaded && !query.isError && rows.length === 0 && !query.hasNextPage && (
            <p className="py-4 text-center text-sm text-text-secondary">{t('EMPTY')}</p>
          )}

          {query.hasNextPage && (
            <GroupTail
              enabled={shouldFetch && !query.isFetchingNextPage}
              onLoadMore={() => void query.fetchNextPage()}
              testId={`entity-group-sentinel-${group.slug}`}
            />
          )}
          {query.isFetchingNextPage && (
            <div
              className="flex items-center justify-center py-6"
              role="status"
              data-testid={`entity-group-next-loader-${group.slug}`}
            >
              <span className="sr-only">{t('LOADING')}</span>
              <Spinner />
            </div>
          )}
        </div>
      )}
    </section>
  );
}

export interface LoadedEntityTypeGroupDefinition {
  slug: string;
  label: string;
  entities: Entity[];
}

export interface LoadedEntityTypeGroupsProps {
  groups: LoadedEntityTypeGroupDefinition[];
  renderCard: (
    entity: Entity,
    onPress: (event: PressEvent) => void,
    possibleDuplicate: boolean
  ) => ReactNode;
  onOpen?: (entity: Entity) => void;
  selectionController?: CardSelectionController<Entity>;
  hasNextPage: boolean;
  isFetchingNextPage: boolean;
  onLoadMore: () => void;
  onRenderedEntitiesChange?: (entities: Entity[]) => void;
}

/** Group an already-loaded global stream without presenting projection facet totals. */
export function LoadedEntityTypeGroups({
  groups,
  renderCard,
  onOpen,
  selectionController,
  hasNextPage,
  isFetchingNextPage,
  onLoadMore,
  onRenderedEntitiesChange,
}: LoadedEntityTypeGroupsProps) {
  const { t } = useI18n(['entities']);
  const [collapsedSlugs, setCollapsedSlugs] = useState<ReadonlySet<string>>(new Set());
  const toggleCollapsed = useCallback((slug: string) => {
    setCollapsedSlugs((previous) => {
      const next = new Set(previous);
      if (next.has(slug)) next.delete(slug);
      else next.add(slug);
      return next;
    });
  }, []);
  const renderedEntities = useMemo(
    () => groups.flatMap((group) => (collapsedSlugs.has(group.slug) ? [] : group.entities)),
    [collapsedSlugs, groups]
  );
  const orderedIds = useMemo(() => renderedEntities.map((entity) => entity.id), [renderedEntities]);
  const duplicateIds = useMemo(() => duplicateNameEntityIds(renderedEntities), [renderedEntities]);
  const handleItemPress = useCardPressHandler(orderedIds, onOpen, selectionController);

  useLayoutEffect(() => {
    onRenderedEntitiesChange?.(renderedEntities);
  }, [onRenderedEntitiesChange, renderedEntities]);

  return (
    <div className="space-y-2" data-testid="loaded-entity-type-groups">
      {groups.map((group) => {
        const isCollapsed = collapsedSlugs.has(group.slug);
        const contentId = `loaded-entity-type-group-${group.slug}`;
        const headingId = `${contentId}-heading`;
        return (
          <section key={group.slug} aria-labelledby={headingId}>
            <GroupDivider
              label={group.label}
              count={group.entities.length}
              isCollapsed={isCollapsed}
              onToggle={() => toggleCollapsed(group.slug)}
              controlsId={contentId}
              headingId={headingId}
              testId={`loaded-entity-group-toggle-${group.slug}`}
            />
            {!isCollapsed && (
              <div id={contentId}>
                <GroupGrid id={`${contentId}-grid`} label={group.label} labelledBy={headingId}>
                  {group.entities.map((entity) => (
                    <div key={entity.id} role="listitem">
                      {renderCard(
                        entity,
                        (event) => handleItemPress(entity, event),
                        duplicateIds.has(entity.id)
                      )}
                    </div>
                  ))}
                </GroupGrid>
              </div>
            )}
          </section>
        );
      })}

      {hasNextPage && (
        <GroupTail
          enabled={!isFetchingNextPage}
          onLoadMore={onLoadMore}
          testId="loaded-entity-groups-sentinel"
        />
      )}
      {isFetchingNextPage && (
        <div className="flex items-center justify-center py-6" role="status">
          <span className="sr-only">{t('LOADING')}</span>
          <Spinner />
        </div>
      )}
    </div>
  );
}

function GroupTail({
  enabled,
  onLoadMore,
  testId,
}: {
  enabled: boolean;
  onLoadMore: () => void;
  testId: string;
}) {
  const appScrollElement = useAppScrollElement();
  const [node, setNode] = useState<HTMLDivElement | null>(null);

  useEffect(() => {
    if (!enabled || node === null || typeof IntersectionObserver === 'undefined') return;
    const root = getIntersectionRoot(appScrollElement, node);
    const observer = new IntersectionObserver(
      (entries) => {
        if (entries.some((entry) => entry.isIntersecting)) onLoadMore();
      },
      { root, rootMargin: IN_VIEW_ROOT_MARGIN }
    );
    observer.observe(node);
    return () => observer.disconnect();
  }, [appScrollElement, enabled, node, onLoadMore]);

  return <div ref={setNode} aria-hidden="true" data-testid={testId} />;
}

/** A group's accessible collapsible divider. */
export function GroupDivider({
  label,
  count,
  isCollapsed,
  onToggle,
  controlsId,
  testId,
  countTestId,
  headingId,
}: {
  label: string;
  count?: number;
  isCollapsed: boolean;
  onToggle: () => void;
  controlsId: string;
  testId?: string;
  countTestId?: string;
  headingId?: string;
}) {
  return (
    <h2 className="w-full">
      <button
        type="button"
        onClick={onToggle}
        aria-expanded={!isCollapsed}
        aria-controls={controlsId}
        data-testid={testId}
        className={clsx(
          'group/header flex w-full items-center gap-2.5 rounded-lg px-1.5 py-2 text-left',
          'transition-colors duration-150 hover:bg-[var(--color-text)]/[0.04]',
          'focus-visible:ring-2 focus-visible:ring-[var(--color-focus-ring,var(--color-primary))] focus-visible:outline-none'
        )}
      >
        <ChevronDown
          aria-hidden="true"
          className={clsx(
            'h-4 w-4 shrink-0 text-text-secondary',
            'transition-transform duration-200 motion-reduce:transition-none',
            'group-hover/header:text-text',
            isCollapsed && '-rotate-90'
          )}
        />
        <span id={headingId} className="shrink-0 text-sm font-semibold tracking-wide text-text">
          {label}
        </span>
        {count !== undefined && (
          <span
            data-testid={countTestId}
            className={clsx(
              'shrink-0 rounded-full border border-[var(--surface-border)] px-2 py-px',
              'text-xs tabular-nums text-text-secondary'
            )}
          >
            {count}
          </span>
        )}
        <span
          aria-hidden="true"
          className="h-px min-w-6 flex-1 bg-gradient-to-r from-[var(--color-text)]/20 to-transparent"
        />
      </button>
    </h2>
  );
}

/** One group's responsive card grid, using the shared card column math. */
export function GroupGrid({
  id,
  label,
  labelledBy,
  children,
}: {
  id: string;
  label: string;
  labelledBy?: string;
  children: ReactNode;
}) {
  const config = useCardConfig();
  const containerRef = useRef<HTMLDivElement | null>(null);
  const { columnCount } = useGridColumns(containerRef, {
    minColumnWidth: MIN_COLUMN_WIDTHS[config.size],
    gap: GRID_GAP,
  });
  return (
    <div
      id={id}
      ref={containerRef}
      role="list"
      aria-label={labelledBy ? undefined : label}
      aria-labelledby={labelledBy}
      className="motion-safe:animate-fade-in px-1.5 pt-1 pb-3"
      style={{
        display: 'grid',
        gridTemplateColumns: `repeat(${columnCount}, minmax(0, 1fr))`,
        gap: GRID_GAP,
      }}
    >
      {children}
    </div>
  );
}
