/**
 * Entities-on-the-asset data plane.
 *
 * - `useAssetEntities` — the grouped whole-asset relations read
 *   (`GET /entities/assets/{id}/relationships`). Structural empty shape
 *   (`groups: []`) is the normal no-links state, never a 404.
 * - `useLinkEntity` — `POST /entities/assets/{id}/relationships`
 *   (strict `"asset" ∈ sourceTypes` opt-in enforced server-side).
 * - `useConstrainedEntitySearch` — the ＋ Link picker's target search
 *   (`GET /entities?relationshipType=&q=` — the server constrains
 *   results to the type's allowed targets).
 */

import { useEffect, useMemo } from 'react';
import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { api } from '@/shared/api';
import type { ApiResponse } from '@/shared/api';
import { assetDetailKeys } from './keys';

/** One link row: edge truth + honestly-degraded target summary. */
export interface AssetEntityLink {
  relationshipId: string;
  entityId: string;
  entityType?: string | null;
  /** Target entity name — null when the entity is deleted/missing (degraded). */
  name?: string | null;
  relationshipType: string;
  /**
   * Lifecycle of the linked entity: `active`, `trashed` (restorable) or `gone` (purged).
   * Absent on an older API, which reads as `active`.
   */
  entityStatus?: 'active' | 'trashed' | 'gone' | string | null;
  /** Typed edge metadata (user keys verbatim — e.g. relevance/confidence). */
  attributes: Record<string, unknown>;
  createdAt?: string | null;
  createdBy?: string | null;
}

export interface AssetEntityGroup {
  relationshipType: string;
  count: number;
  links: AssetEntityLink[];
}

interface AssetEntitiesResponse {
  assetId: string;
  groups: AssetEntityGroup[];
  pagination?: {
    nextCursor?: string | null;
    hasMore?: boolean;
    pageSize?: number;
  };
}

const assetEntitiesKey = (assetId: string) =>
  [...assetDetailKeys.detail(assetId), 'entities'] as const;

/**
 * Merge a page's groups into what is already loaded, BY TYPE.
 *
 * The server paginates the LINKS and then groups whatever landed on the page, so one
 * relationship type routinely spans several pages and the same type reappears on each.
 * Appending the pages' group arrays would therefore render two "Contains scene"
 * headings with a split list under each — and `count` is the count WITHIN a page, so
 * the group total has to be recomputed from the merged rows rather than summed from a
 * field that describes a slice.
 *
 * A link already present is not added twice: a refetch while the user is paging can
 * legitimately re-deliver a row, and `relationshipId` is the identity the list keys on.
 */
export interface AssetEntitiesOptions {
  /** Follow cursor pages until the server reports that the relation list is complete. */
  autoFetchAll?: boolean;
}

function mergeGroups(pages: AssetEntitiesResponse[]): AssetEntityGroup[] {
  const byType = new Map<string, { group: AssetEntityGroup; seen: Set<string> }>();
  const order: string[] = [];
  for (const page of pages) {
    for (const incoming of page?.groups ?? []) {
      let entry = byType.get(incoming.relationshipType);
      if (!entry) {
        entry = {
          group: { relationshipType: incoming.relationshipType, count: 0, links: [] },
          seen: new Set<string>(),
        };
        byType.set(incoming.relationshipType, entry);
        order.push(incoming.relationshipType);
      }
      for (const link of incoming.links ?? []) {
        if (entry.seen.has(link.relationshipId)) continue;
        entry.seen.add(link.relationshipId);
        entry.group.links.push(link);
      }
      entry.group.count = entry.group.links.length;
    }
  }
  return order.map((type) => byType.get(type)!.group);
}

/**
 * Fetch the asset's whole-asset entity relations, grouped by type.
 *
 * Paginated, because the read is NOT the whole asset in one answer and treating it as
 * one silently hid data. The server slices the links at 50 by default and sorts them by
 * `(relationship_type, created_at, relationship_id)` BEFORE slicing, so an asset with
 * many links of an alphabetically-early type pushes every other type off page one. On a
 * real episode — 76 extracted scenes and 12 recognised actors — page one was 50
 * `contains-scene` rows and nothing else, and the cast sat on page two with no way to
 * ask for it: this hook requested one page and dropped `pagination` on the floor.
 *
 * `useInfiniteQuery` rather than a bigger page size. A larger first page would move the
 * cliff rather than remove it, and it is not free: the route resolves each link's target
 * entity with its own read, so the page size is also a latency knob. Cursor pages are
 * followed to exhaustion by default; page-level preload owns that work in the asset UI.
 */
export function useAssetEntities(assetId: string | undefined, options?: AssetEntitiesOptions) {
  const query = useInfiniteQuery({
    queryKey: assetEntitiesKey(assetId ?? ''),
    initialPageParam: null as string | null,
    queryFn: async ({ pageParam }) => {
      const path = `entities/assets/${encodeURIComponent(assetId!)}/relationships`;
      const response = await api.get<ApiResponse<AssetEntitiesResponse>>(
        pageParam ? `${path}?cursor=${encodeURIComponent(pageParam)}` : path
      );
      return response.data;
    },
    getNextPageParam: (lastPage) =>
      lastPage?.pagination?.hasMore ? (lastPage.pagination.nextCursor ?? null) : null,
    enabled: !!assetId,
    staleTime: 30 * 1000,
  });

  const autoFetchAll = options?.autoFetchAll ?? true;
  const { hasNextPage, isFetchingNextPage, isFetchNextPageError, fetchNextPage } = query;
  useEffect(() => {
    if (autoFetchAll && hasNextPage && !isFetchingNextPage && !isFetchNextPageError) {
      void fetchNextPage();
    }
  }, [autoFetchAll, hasNextPage, isFetchingNextPage, isFetchNextPageError, fetchNextPage]);

  const groups = useMemo(() => mergeGroups(query.data?.pages ?? []), [query.data?.pages]);

  return { ...query, groups };
}

/** Create an asset→entity link (refreshes the tab on success). */
export function useLinkEntity(assetId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async ({
      relationshipType,
      targetEntityId,
    }: {
      relationshipType: string;
      targetEntityId: string;
    }) => {
      const response = await api.post<ApiResponse<Record<string, unknown>>>(
        `entities/assets/${encodeURIComponent(assetId)}/relationships`,
        { relationshipType, targetEntityId }
      );
      return response.data;
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: assetEntitiesKey(assetId) });
    },
  });
}

/** Minimal entity summary the picker renders. */
export interface EntityPickerItem {
  entityId: string;
  name: string;
  entityType?: string | null;
}

interface RawPickerItem {
  entityId?: string;
  id?: string;
  name?: string;
  entityTypeId?: string;
  entityType?: string;
}

/**
 * Contract-constrained target search for the ＋ Link picker:
 * the server resolves the relationship type and constrains results to its
 * allowed target types. Disabled until a type is chosen.
 */
export function useConstrainedEntitySearch(relationshipType: string | null, q: string) {
  return useQuery({
    queryKey: ['entities', 'picker', relationshipType ?? '', q],
    queryFn: async () => {
      const params = new URLSearchParams({ relationshipType: relationshipType! });
      if (q.trim()) params.set('q', q.trim());
      const response = await api.get<ApiResponse<{ items: RawPickerItem[] }>>(`entities?${params}`);
      return (response.data?.items ?? []).map(
        (raw): EntityPickerItem => ({
          entityId: raw.entityId ?? raw.id ?? '',
          name: raw.name ?? raw.entityId ?? raw.id ?? '',
          entityType: raw.entityTypeId ?? raw.entityType ?? null,
        })
      );
    },
    enabled: !!relationshipType,
    staleTime: 15 * 1000,
  });
}
