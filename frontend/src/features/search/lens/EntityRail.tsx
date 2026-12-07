/**
 * The entity rail (entity lens, plan E.3).
 *
 * Entities matching the query, ranked by name and alias, each carrying its linked-asset
 * count. It is a SEPARATE query from the asset rail — same `/search`, restricted to the
 * `entity` document kind — because the two kinds are not fused: an entity matches by name,
 * an asset by content, and one ranked list of both would interleave them arbitrarily.
 *
 * The cards ARE the entity list page's cards (`useEntityListCardRenderer`) in the list
 * page's grid (`GroupGrid`), under the same Appearance config. A search hit carries the
 * list item's wire shape but not its resolved art or metadata, so each hit is also read
 * through the entity detail query — the SAME cache key the detail route uses, so opening a
 * card renders from cache — and the card upgrades in place when that read lands.
 *
 * Two renderings from one component:
 *
 * - `variant="strip"` — a compact row above the asset grid (the Assets lens, when entities
 *   also matched). Pressing a card pivots: it sets the entity as a filter on the asset rail.
 * - `variant="grid"` — the full entity grid (the Entities lens). Pressing opens the entity.
 */
import { useMemo, type ReactNode } from 'react';
import { useNavigate } from '@tanstack/react-router';
import { useQueries, useQuery, useQueryClient } from '@tanstack/react-query';
import { clsx } from 'clsx';

import { api, ApiError } from '@/shared/api';
import { useI18n } from '@/i18n';
import { CardConfigProvider } from '@/shared/components/cards/context/CardConfigContext';
import {
  ENTITY_DETAIL_STALE_MS,
  entityKeys,
  fetchEntity,
  toEntity,
  type RawEntityListItem,
} from '@/features/entities/api';
import { useEntityListCardRenderer } from '@/features/entities/components/EntityListCard';
import { GroupGrid } from '@/features/entities/components/EntityTypeGroups';
import type { Entity } from '@/features/entities/types';

import { rememberEntityNames } from '../entityNames';
import { ENTITY_FIELDS } from '../entityTokens';
import { isProfileRevisionChanged, RAIL_TYPES, searchKeys, useSearchCapabilities } from '../api';
import type { SearchCapabilities, SearchResponse } from '../types';

export interface EntityRailProps {
  /** The free-text query, with `#` tokens already compiled out. */
  query: string;
  /**
   * Rendered under the empty grid. The route uses it when the reader EXPLICITLY chose Entities
   * and then typed media text: the pill is never silently overridden, so the page offers the
   * one-click way out instead of leaving them on an empty entity grid.
   */
  emptyAction?: ReactNode;
  /** Filters for the entity rail — `entity.type` from `#type` tokens. */
  entityValues: Record<string, string[]>;
  /** Entity ids named directly by `#` tokens; the rail SELECTS these. */
  selectedEntityIds: string[];
  profileId?: string;
  variant: 'strip' | 'grid';
  /** Assets-lens pivot: filter the asset rail to this entity. */
  onFilterByEntity?: (entityId: string, label: string) => void;
  /** See `useEntityRail`: a lone `#` lists every entity rather than nothing. */
  listAll?: boolean;
  className?: string;
}

/** An entity search hit: the Entity Service's list-item wire shape, plus search fields. */
type EntityHit = RawEntityListItem & { docId?: string };

/**
 * The values the entity rail filters on: the facet selections on entity fields plus the
 * `#` token values.
 *
 * The rail is its own query, so a facet picked on an entity field (the live filter,
 * `entity.analysisStatus`) has to reach it as well. It used to receive only the token values,
 * so the Entities view showed the filter's chip and returned every entity matching the text.
 */
export function entityRailFilterValues(
  facetValues: Record<string, string[]> | undefined,
  tokenValues: Record<string, string[]>
): Record<string, string[]> {
  const values: Record<string, string[]> = {};
  for (const [fieldId, selected] of Object.entries(facetValues ?? {})) {
    if (fieldId.startsWith('entity.') && selected.length > 0) values[fieldId] = [...selected];
  }
  for (const [fieldId, selected] of Object.entries(tokenValues)) {
    values[fieldId] = [...new Set([...(values[fieldId] ?? []), ...selected])];
  }
  return values;
}

/**
 * The entity rail's `POST /search` body. Pure and exported so the request contract is
 * testable without a router, a query client or a profile fetch.
 *
 * The free text is sent as typed; the entity channel's own grammar (implicit OR, search plan
 * 2.2) does the OR-ing server-side, so quoted phrases and explicit operators keep their meaning.
 */
export function buildEntityRailBody({
  query,
  entityValues,
  selectedEntityIds,
  profileId,
}: {
  query: string;
  entityValues: Record<string, string[]>;
  selectedEntityIds: string[];
  profileId?: string;
}) {
  const values: Record<string, string[]> = { ...entityValues };
  // A named entity is a selection: ask for exactly those ids rather than a name match,
  // so `#person:e-1` shows e-1 even when the free text would not have ranked it.
  if (selectedEntityIds.length > 0) values['entity.id'] = selectedEntityIds;
  return {
    // The query as typed. The entity channel parses it under its OWN grammar — implicit OR
    // — so "ellery interview" ranks entities by how many words matched while
    // a quoted name stays one phrase. The rail used to comma-join the words to force OR, which
    // split phrases, overran `maxOrGroups` and turned a typed `OR` into a search word.
    q: query.trim(),
    semantic: false,
    pageSize: 24,
    // Scope, not a facet: only the entity channel is dispatched, and it
    // works on a profile that does not expose `content.documentKind` as a facet.
    types: [...RAIL_TYPES.entities],
    ...(profileId ? { profileId } : {}),
    ...(Object.keys(values).length ? { filters: { values } } : {}),
  };
}

export function useEntityRail({
  query,
  entityValues,
  selectedEntityIds,
  profileId,
  enabled,
  listAll = false,
}: Pick<EntityRailProps, 'query' | 'entityValues' | 'selectedEntityIds' | 'profileId'> & {
  enabled: boolean;
  /**
   * Fetch even with nothing to match on. A lone `#` submitted from the bar is an explicit
   * ask for the entity view with no narrowing — "show me the entities" — and answering it
   * with nothing would make the one gesture the pill advertises produce an empty page.
   * Off by default so the rail under `all` still costs nothing when there is no ask.
   */
  listAll?: boolean;
}) {
  const body = useMemo(
    () => buildEntityRailBody({ query, entityValues, selectedEntityIds, profileId }),
    [query, entityValues, selectedEntityIds, profileId]
  );

  const hasAsk =
    listAll ||
    query.trim().length > 0 ||
    selectedEntityIds.length > 0 ||
    Object.keys(entityValues).length > 0;

  const queryClient = useQueryClient();
  const capabilities = useSearchCapabilities({ profileId });
  const profileRevision = capabilities.data?.profile?.revision;
  return useQuery({
    queryKey: ['search', 'entity-rail', body, listAll, profileRevision ?? null],
    enabled: enabled && hasAsk,
    queryFn: async ({ signal }) => {
      const post = (revision: number | undefined) =>
        api.post<{ data?: SearchResponse }>(
          'search',
          typeof revision === 'number' ? { ...body, profileRevision: revision } : body,
          { signal }
        );
      let response;
      try {
        response = await post(profileRevision);
      } catch (error) {
        if (!isProfileRevisionChanged(error)) throw error;
        // Same recovery as the asset rail: refresh capabilities, retry once.
        // `invalidateQueries` awaits the refetch of the ACTIVE capabilities query the page
        // already holds, so the cache now carries the current revision.
        await queryClient.invalidateQueries({ queryKey: searchKeys.capabilities(profileId) });
        const fresh = queryClient.getQueryData<SearchCapabilities>(
          searchKeys.capabilities(profileId)
        );
        response = await post(fresh?.profile?.revision);
      }
      const items = (response.data?.items ?? []) as EntityHit[];
      rememberEntityNames(
        items
          .filter((i) => i.entityId)
          .map((i) => ({ id: i.entityId as string, name: i.name ?? '' }))
      );
      return items.filter((i) => i.entityId).map(toEntity);
    },
    staleTime: 30_000,
  });
}

export function EntityRail({
  query,
  entityValues,
  selectedEntityIds,
  profileId,
  variant,
  onFilterByEntity,
  listAll = false,
  emptyAction,
  className,
}: EntityRailProps) {
  const { t } = useI18n(['search']);
  const navigate = useNavigate();
  const rail = useEntityRail({
    query,
    entityValues,
    selectedEntityIds,
    profileId,
    enabled: true,
    listAll,
  });
  const hits = rail.data ?? [];
  // Hydrate each hit through the detail read, keeping the hit as the placeholder so the
  // grid renders at once and each card upgrades in place (art, field columns) as it lands.
  //
  // A hit whose detail read answers 404 is a search document for an entity that no longer
  // exists. It resolves to `null` (no error, so nothing is logged) and is dropped rather
  // than rendered as a card that opens onto "not found". That is why the rail reads under
  // its own key and seeds the detail key on success: a `null` must never sit under
  // `entityKeys.detail`, which the detail page reads as an entity.
  const queryClient = useQueryClient();
  const details = useQueries({
    queries: hits.map((hit) => ({
      queryKey: [...entityKeys.detail(hit.id), 'search-rail'] as const,
      queryFn: async (): Promise<Entity | null> => {
        try {
          const entity = await fetchEntity(hit.id, { suppressGlobalError: true });
          queryClient.setQueryData(entityKeys.detail(hit.id), entity);
          return entity;
        } catch (error) {
          if (ApiError.isApiError(error) && error.status === 404) return null;
          throw error;
        }
      },
      staleTime: ENTITY_DETAIL_STALE_MS,
      retry: false,
    })),
  });
  const entities: Entity[] = hits
    .map((hit, i) => {
      const detail = details[i];
      if (detail?.data === null) return null;
      return detail?.data ?? hit;
    })
    .filter((entity): entity is Entity => entity !== null);
  const entityIds = useMemo(() => entities.map((entity) => entity.id), [entities]);
  const renderCard = useEntityListCardRenderer('search', entityIds);

  if (rail.isLoading) {
    return (
      <div
        className={clsx('animate-pulse text-sm text-text-tertiary', className)}
        data-testid="entity-rail-loading"
      >
        {t('LENS.LOADING_ENTITIES')}
      </div>
    );
  }
  if (entities.length === 0) {
    if (variant === 'strip') return null;
    return (
      <div
        className={clsx('py-16 text-center text-sm text-text-secondary', className)}
        data-testid="entity-rail-empty"
      >
        {t('LENS.NO_ENTITIES')}
        {emptyAction && <div className="mt-3">{emptyAction}</div>}
      </div>
    );
  }

  const open = (entity: Entity) =>
    void navigate({ to: '/metadata/entities/$entityId', params: { entityId: entity.id } });

  // The entity list page's provider, so these cards follow the same Appearance settings.
  if (variant === 'strip') {
    return (
      <CardConfigProvider screenContext="entities" sizeMode="user-adjustable">
        <section
          aria-label={t('LENS.MATCHING_ENTITIES')}
          className={clsx('mb-4', className)}
          data-testid="entity-rail-strip"
        >
          <div className="mb-2 flex items-baseline gap-2">
            <h2 className="text-sm font-medium text-text">{t('LENS.MATCHING_ENTITIES')}</h2>
            <span className="text-xs text-text-tertiary">{t('LENS.STRIP_HINT')}</span>
          </div>
          <div className="flex gap-3 overflow-x-auto pb-1">
            {entities.slice(0, 12).map((entity) => (
              <div key={entity.id} className="w-56 shrink-0" data-testid="entity-rail-card">
                {renderCard(entity, () =>
                  onFilterByEntity ? onFilterByEntity(entity.id, entity.name) : open(entity)
                )}
              </div>
            ))}
          </div>
        </section>
      </CardConfigProvider>
    );
  }

  return (
    <CardConfigProvider screenContext="entities" sizeMode="user-adjustable">
      <div className={className} data-testid="entity-rail-grid">
        <GroupGrid id="entity-rail-grid-body" label={t('LENS.ENTITIES')}>
          {entities.map((entity) => (
            <div key={entity.id} role="listitem" data-testid="entity-rail-card">
              {renderCard(entity, () => open(entity))}
            </div>
          ))}
        </GroupGrid>
      </div>
    </CardConfigProvider>
  );
}

export { ENTITY_FIELDS };
