/**
 * Entity API hooks.
 *
 * Wires the entities screen to the real Entity Service list endpoint
 * (`GET /v1/entities`). Until the entity write/list path ships, the
 * endpoint may be absent; the query degrades gracefully (no retry) and the
 * screen shows its empty state rather than stub data.
 */

import type { Provenance } from '@/shared/provenance/types';
import {
  keepPreviousData,
  useInfiniteQuery,
  useMutation,
  useQuery,
  useQueryClient,
} from '@tanstack/react-query';
import {
  readFieldDisplay,
  readUnnamedKeys,
  type FieldDisplayEntry,
  type UnnamedKeys,
} from '@/features/asset-detail/components/panels/asset-metadata/metadata-model';
import type { QueryClient } from '@tanstack/react-query';
import { useCallback, useEffect } from 'react';
import { activityFromResponse, recordPendingActivity } from './pendingActivity';
import {
  capSummaryLinkCounts,
  cappedFacets,
  forgetLinkCeilings,
  recordRemovals,
  useLinkCeilings,
  withoutRecentRemovals,
} from './recentlyRemoved';
import { useEntityFacePermissions } from '@/authorization';
import { useAuthUser } from '@/features/auth/store/authStore';
import { api, createQueryKeys, type ApiListResponse, type ApiResponse } from '@/shared/api';
import { DEFAULT_INFINITE_PAGE_SIZE } from '@/shared/api/pagination';
import { DEFAULT_ART_SLOT, type ArtSlot, type BakedArt } from '@/shared/imaging/art-bake';
import type { ArtAttribution } from '@/shared/imaging/art-credit';
import { logger } from '@/utils/logger';
import { FIELD_UNITS, type FieldUnit } from '@/features/schema/jobs';
import type { FieldFormat } from '@/shared/utils/fieldValue';
import { readValueNames } from '@/shared/utils/localizedName';
import {
  ENTITY_ORIGINS,
  IDENTITY_KINDS,
  IDENTITY_LIFECYCLE_STATES,
  IDENTITY_VERIFICATION_STATES,
  type Entity,
  type EntityOrigin,
  type EntityTypeId,
  type IdentityKind,
  type IdentityLifecycleState,
  type IdentityVerificationState,
} from '../types';
import type { ResolvedView } from '../view-renderer/types';

export interface EntityListFilters {
  /**
   * Optional entity-type filter (server-side). A free-form type slug — either
   * a built-in system type or a tenant-authored one — so it is not limited to
   * the legacy `EntityType` union.
   */
  type?: string;
  /**
   * Free-text attribute search. When present the list endpoint switches from
   * the DynamoDB browse Query to relevance-ranked OpenSearch matching over
   * name / aliases / external ids (tenant-filtered, shared `entities-0001`
   * index). Debounce before passing it in.
   */
  q?: string;
  /** Server-side identity facets. */
  identityKind?: IdentityKind;
  verificationState?: IdentityVerificationState;
  /**
   * Comma-joined lifecycle states, or the literal `'all'` to opt out of
   * filtering entirely. Omitting it applies the server's default, which excludes
   * `draft` and `merged` — so the UI sends this explicitly whenever the user has
   * changed the selection, and relies on the default otherwise.
   */
  lifecycleState?: string;
  /** Server order: `name`, `createdAt`, `updatedAt` or `field.<name>`, `-` for descending. */
  sort?: string;
  /**
   * Metadata field filters (`field.<name>`, repeated for OR). Needs exactly one `type`; the
   * server refuses a field the type's schema does not mark filterable.
   */
  fields?: Record<string, string[]>;
}

export const entityKeys = createQueryKeys<EntityListFilters>('entities');

/** Raw list item as returned by the Entity Service (camelCase wire shape). */
export interface RawEntityListItem {
  entityId?: string;
  id?: string;
  entityTypeId?: string;
  name?: string;
  aliases?: string[];
  thumbnail?: string;
  thumbnailAssetType?: string;
  primaryAssetId?: string;
  primaryAssetEdge?: {
    relationshipId?: string;
    relationshipType?: string;
    startTime?: number | string | null;
    endTime?: number | string | null;
    guestStartTime?: number | string | null;
    parts?: Array<{ startTime?: number | string | null; endTime?: number | string | null }> | null;
  } | null;
  externalIds?: Record<string, string>;
  metadata?: Record<string, unknown>;
  status?: string;
  confidence?: number;
  origin?: string;
  identityKind?: string;
  lifecycleState?: string;
  verificationState?: string;
  mergedInto?: string;
  /** An entity search hit's `analysis_status` (the index document carries no metadata). */
  analysisStatus?: string;
  coreVersion?: number;
  deletedAt?: string;
  deletedBy?: string;
  purgeAt?: string;
  assetCount?: number;
  relationshipCount?: number;
  createdAt?: string;
  createdBy?: string;
  updatedAt?: string;
  updatedBy?: string;
  /** The ONE provenance stamp recorded at creation (detail read). */
  provenance?: Provenance | null;
}

const ENTITY_STATUSES: ReadonlyArray<Entity['status']> = [
  'active',
  'inactive',
  'deprecated',
  'deleted',
  'purging',
];

const ANALYSIS_STATUSES: readonly ('live' | 'final')[] = ['live', 'final'];

/**
 * Narrow a wire string to a closed union, or drop it.
 *
 * Dropping rather than defaulting is the point. `status` above collapses an
 * unrecognised value to `'active'`, which is defensible for a field that is
 * always present — but doing the same for `verificationState` would invent a
 * claim about whether a person's name was confirmed. An unknown value here means
 * the frontend is older than the backend, and rendering nothing is the honest
 * answer.
 */
function narrow<T extends string>(value: string | undefined, allowed: readonly T[]): T | undefined {
  return value !== undefined && (allowed as readonly string[]).includes(value)
    ? (value as T)
    : undefined;
}

/**
 * Map a raw API list item to the UI `Entity` view model (defensive defaults).
 *
 * Exported because an entity SEARCH hit carries the same camelCase wire shape, and the
 * search results page renders its entities with the list page's card.
 */
export function toEntity(raw: RawEntityListItem): Entity {
  const status = ENTITY_STATUSES.includes(raw.status as Entity['status'])
    ? (raw.status as Entity['status'])
    : 'active';
  // `narrow` against the shared list, NOT a hand-rolled comparison. The hand-rolled one
  // only admitted `manual` and `workflow`, so every pipeline-minted entity (`system`)
  // arrived with `origin: undefined` and lost its chip before any renderer saw it — the
  // check never consulted the type, so widening the type could not have caught it.
  const origin = narrow<EntityOrigin>(raw.origin, ENTITY_ORIGINS);

  return {
    id: raw.entityId ?? raw.id ?? '',
    // Passed through as-is. This used to be `(raw.entityTypeId ?? 'person') as
    // EntityType`, which force-cast every slug into a five-member union and
    // silently relabelled any imported or tenant-authored type as a person. An
    // absent slug now stays absent — the card and section code resolves it
    // against the live catalog and falls back to a neutral label, which is a
    // visible unknown rather than a plausible wrong answer.
    entityTypeId: (raw.entityTypeId ?? '') as EntityTypeId,
    name: raw.name ?? '',
    aliases: raw.aliases,
    thumbnail: raw.thumbnail,
    thumbnailAssetType: raw.thumbnailAssetType,
    primaryAssetId: raw.primaryAssetId,
    // Absent on list items (only the detail route resolves it) and null when the
    // primary is unlinked — both read as "no edge", so the header plays from 0.
    primaryAssetEdge:
      raw.primaryAssetEdge && raw.primaryAssetEdge.relationshipId
        ? {
            relationshipId: raw.primaryAssetEdge.relationshipId,
            relationshipType: raw.primaryAssetEdge.relationshipType ?? '',
            startTime: raw.primaryAssetEdge.startTime,
            endTime: raw.primaryAssetEdge.endTime,
            // An interview's guest start and an interview's or a story's parts.
            ...(raw.primaryAssetEdge.guestStartTime != null
              ? { guestStartTime: raw.primaryAssetEdge.guestStartTime }
              : {}),
            ...(Array.isArray(raw.primaryAssetEdge.parts)
              ? { parts: raw.primaryAssetEdge.parts }
              : {}),
          }
        : undefined,
    externalIds: raw.externalIds,
    metadata: raw.metadata ?? {},
    status,
    confidence: raw.confidence,
    origin,
    identityKind: narrow<IdentityKind>(raw.identityKind, IDENTITY_KINDS),
    lifecycleState: narrow<IdentityLifecycleState>(raw.lifecycleState, IDENTITY_LIFECYCLE_STATES),
    verificationState: narrow<IdentityVerificationState>(
      raw.verificationState,
      IDENTITY_VERIFICATION_STATES
    ),
    mergedInto: raw.mergedInto,
    analysisStatus: narrow<'live' | 'final'>(raw.analysisStatus, ANALYSIS_STATUSES),
    coreVersion: raw.coreVersion,
    deletedAt: raw.deletedAt,
    deletedBy: raw.deletedBy,
    purgeAt: raw.purgeAt,
    assetCount: raw.assetCount ?? 0,
    relationshipCount: raw.relationshipCount ?? 0,
    createdAt: raw.createdAt ?? '',
    provenance: raw.provenance ?? null,
    createdBy: raw.createdBy ?? '',
    updatedAt: raw.updatedAt ?? '',
    updatedBy: raw.updatedBy ?? '',
  };
}

/**
 * Seed the entity-DETAIL cache from a list row.
 *
 * The list and detail endpoints serialize the same model server-side
 * (`EntityDetailResponse.from_item` in both `list_entities.py` and `get_entity.py`), so a
 * list row is a complete detail payload.
 *
 * It exists because the renderer reads `entityTypeId` synchronously off
 * `entityKeys.detail(id)`; without the seed, list and detail keys are disjoint and a
 * list→detail click takes the cold two-wave path even though the type was on screen.
 *
 * Never clobbers an existing entry — an authoritative or in-flight payload always wins.
 * `updatedAt: 0` marks it instantly stale so `useEntity` still issues its authoritative
 * read; the seed buys a synchronous type, not a substitute for the read.
 */
function seedEntityDetailCache(queryClient: QueryClient, entities: Entity[]): void {
  for (const entity of entities) {
    if (!entity.id) continue;
    const key = entityKeys.detail(entity.id);
    if (queryClient.getQueryData<Entity>(key) !== undefined) continue;
    queryClient.setQueryData<Entity>(key, entity, { updatedAt: 0 });
  }
}

/**
 * List entities from the Entity Service, mapped to the UI view model.
 *
 * `retry: false` keeps the screen responsive while the backend list endpoint
 * is still being built; an error/empty response surfaces the empty state.
 *
 * Also seeds the detail cache — see {@link seedEntityDetailCache} for why.
 */
export function useEntities(filters: EntityListFilters = {}, options?: { enabled?: boolean }) {
  const queryClient = useQueryClient();
  return useQuery<Entity[]>({
    queryKey: entityKeys.list(filters),
    // `enabled` so a caller that only sometimes needs the list does not have to move the
    // hook — the view builder's sample picker reads this only while the preview is open,
    // and the builder's page-open read set is pinned at one request.
    enabled: options?.enabled ?? true,
    queryFn: async () => {
      const qs = entityListParams(filters).toString();
      const response = await api.get<ApiListResponse<RawEntityListItem>>(
        qs ? `entities?${qs}` : 'entities'
      );
      const entities = withoutRecentRemovals(response.data.items.map(toEntity));
      seedEntityDetailCache(queryClient, entities);
      return entities;
    },
    retry: false,
    staleTime: 30 * 1000,
  });
}

/** Build the `GET /entities` query string for a filter set (shared by both list hooks). */
function entityListParams(filters: EntityListFilters): URLSearchParams {
  const params = new URLSearchParams();
  if (filters.type) params.set('type', filters.type);
  if (filters.q) params.set('q', filters.q);
  if (filters.identityKind) params.set('identityKind', filters.identityKind);
  if (filters.verificationState) params.set('verificationState', filters.verificationState);
  if (filters.lifecycleState) params.set('lifecycleState', filters.lifecycleState);
  if (filters.sort) params.set('sort', filters.sort);
  appendFieldFilters(params, filters.fields);
  return params;
}

/** `field.<name>=<value>` per selected value; a repeated parameter is an OR. */
function appendFieldFilters(params: URLSearchParams, fields?: Record<string, string[]>) {
  for (const name of Object.keys(fields ?? {}).sort()) {
    for (const value of fields?.[name] ?? []) params.append(`field.${name}`, value);
  }
}

/**
 * Rows per browse page.
 *
 * The shared infinite-scroll default (50), NOT the server's `_MAX_PAGE_SIZE` of 100 —
 * which is what this used to request. An entity card costs materially more than an asset
 * card to produce (a card model per row, built by walking the entity's metadata
 * namespaces), and asking for the ceiling meant the first paint of the list did twice the
 * work of `/assets` before anything appeared. The cursor makes the rest reachable at the
 * same cost per page, so the ceiling bought nothing but a slower first screen.
 */
const ENTITY_PAGE_SIZE = DEFAULT_INFINITE_PAGE_SIZE;

/**
 * Cursor-paginated entity browse for the flat entities grid.
 *
 * {@link useEntities} fetches ONE server page (its consumers — the view
 * builder's sample picker, dialogs — want "some entities", not all of them).
 * The list page's virtualized grid wants the whole tenant reachable through
 * infinite scroll, which is what the cursor was for all along.
 *
 * Search mode (`q`) returns a single page with no cursor (relevance-ranked top
 * page, V1 contract) — `getNextPageParam` reads `nextCursor: null` and stops,
 * so both modes flow through the same hook.
 *
 * Also seeds the detail cache per page — see {@link seedEntityDetailCache}.
 */
export function useInfiniteEntities(
  filters: EntityListFilters = {},
  options: { enabled?: boolean; tenantId?: string } = {}
) {
  const queryClient = useQueryClient();
  const authUser = useAuthUser();
  const tenantId = options.tenantId ?? authUser?.tenantId ?? '';
  return useInfiniteQuery({
    queryKey: [...entityKeys.list(filters), 'tenant', tenantId, 'infinite'],
    enabled: (options.enabled ?? true) && tenantId !== '',
    initialPageParam: null as string | null,
    queryFn: async ({ pageParam }) => {
      const params = entityListParams(filters);
      params.set('pageSize', String(ENTITY_PAGE_SIZE));
      if (pageParam) params.set('cursor', pageParam);
      const response = await api.get<ApiListResponse<RawEntityListItem>>(
        `entities?${params.toString()}`
      );
      const entities = withoutRecentRemovals(response.data.items.map(toEntity));
      seedEntityDetailCache(queryClient, entities);
      return {
        entities,
        nextCursor: response.data.pagination?.nextCursor ?? null,
      };
    },
    getNextPageParam: (lastPage) => lastPage.nextCursor,
    retry: false,
    staleTime: 30 * 1000,
  });
}

export const ENTITY_GROUP_PAGE_SIZE = 25;

export interface EntityTypePageQueryOptions {
  tenantId: string;
  type: string;
  filters?: Omit<EntityListFilters, 'type' | 'q'>;
  initialPageSize?: 25 | 50;
  enabled?: boolean;
}

/** Cursor-paginated authoritative browse for one tenant and entity type. */
export function useInfiniteEntitiesByType({
  tenantId,
  type,
  filters = {},
  initialPageSize = ENTITY_GROUP_PAGE_SIZE,
  enabled = true,
}: EntityTypePageQueryOptions) {
  const queryClient = useQueryClient();
  return useInfiniteQuery({
    queryKey: [...entityKeys.lists(), 'group', tenantId, type, filters, initialPageSize],
    enabled: enabled && tenantId !== '' && type !== '',
    initialPageParam: null as string | null,
    queryFn: async ({ pageParam }) => {
      const params = entityListParams({ ...filters, type });
      params.set('pageSize', String(pageParam === null ? initialPageSize : ENTITY_GROUP_PAGE_SIZE));
      if (pageParam) params.set('cursor', pageParam);
      const response = await api.get<ApiListResponse<RawEntityListItem>>(
        `entities?${params.toString()}`
      );
      const entities = withoutRecentRemovals(response.data.items.map(toEntity));
      seedEntityDetailCache(queryClient, entities);
      return {
        entities,
        nextCursor: response.data.pagination?.nextCursor ?? null,
      };
    },
    getNextPageParam: (lastPage) => lastPage.nextCursor,
    retry: false,
    staleTime: 30 * 1000,
  });
}

/**
 * Fetch a single entity by id from the Entity Service (`GET /entities/{id}`),
 * which reads DynamoDB — the authoritative system of record.
 *
 * `retry: false`; a 404 (entity not found, or the table/write-path not yet
 * built) surfaces as the query's error state so the detail page can render a
 * "not found" message instead of spinning.
 */
export function useEntity(
  entityId: string | null | undefined,
  options: { resolve?: boolean } = {}
) {
  const id = entityId ?? '';
  const resolve = options.resolve === true;
  return useQuery<Entity>({
    // `resolve` is part of the key: the same id returns a different entity with
    // and without it, so sharing one cache entry would make whichever request
    // landed first win.
    queryKey: resolve ? entityKeys.custom('detail', id, 'resolved') : entityKeys.detail(id),
    enabled: id !== '',
    queryFn: () => fetchEntity(id, { resolve }),
    retry: false,
    staleTime: ENTITY_DETAIL_STALE_MS,
  });
}

/** How long a detail read stays fresh. Shared so every reader of the key agrees. */
export const ENTITY_DETAIL_STALE_MS = 30 * 1000;

/**
 * `GET /entities/{id}` as a UI `Entity` — the fetcher behind {@link useEntity}.
 *
 * Exported for callers that read several entities under the SAME cache key
 * (`entityKeys.detail(id)`) through `useQueries`, so what they fetch is what the detail
 * route then renders from cache rather than resolving again.
 */
export async function fetchEntity(
  id: string,
  {
    resolve = false,
    suppressGlobalError = false,
  }: {
    resolve?: boolean;
    /** The caller handles a failure itself (a search card drops a hit that is gone). */
    suppressGlobalError?: boolean;
  } = {}
): Promise<Entity> {
  const response = await api.get<ApiResponse<RawEntityListItem>>(
    resolve ? `entities/${id}?resolve=true` : `entities/${id}`,
    suppressGlobalError ? { suppressGlobalError: true } : undefined
  );
  return toEntity(response.data);
}

/** Input for creating an entity (`POST /entities`). */
export interface CreateEntityInput {
  entityTypeId: string;
  name: string;
  aliases?: string[];
  externalIds?: Record<string, string>;
  metadata?: Record<string, unknown>;
  /**
   * The one identity field a caller may set: it is a
   * description the creator legitimately knows. `lifecycleState` and
   * `verificationState` are derived by the service and rejected if sent — they
   * are assertions about process, and the request model forbids them explicitly
   * rather than dropping them.
   */
  identityKind?: IdentityKind;
}

/**
 * Create a canonical entity. On success the new entity is seeded into the
 * detail cache and the entity lists are invalidated — because the list reads
 * DynamoDB (strongly consistent), the refetch reflects the new entity
 * immediately (no projection lag).
 */
export function useCreateEntity() {
  const queryClient = useQueryClient();
  return useMutation<Entity, Error, CreateEntityInput>({
    mutationFn: async (input) => {
      const response = await api.post<ApiResponse<RawEntityListItem>>('entities', input);
      return toEntity(response.data);
    },
    onSuccess: (entity) => {
      queryClient.setQueryData(entityKeys.detail(entity.id), entity);
      void queryClient.invalidateQueries({ queryKey: entityKeys.lists() });
      void queryClient.invalidateQueries({ queryKey: entityKeys.custom('facets') });
    },
    onError: (error) => {
      logger.error('[Entity] Create failed', { message: error.message });
    },
  });
}

/** Input for updating an entity (`PATCH /entities/{id}`). Partial — only the
 *  provided fields change. */
export interface UpdateEntityInput {
  entityTypeId?: string;
  name?: string;
  aliases?: string[];
  externalIds?: Record<string, string>;
  metadata?: Record<string, unknown>;
}

/**
 * Update a canonical entity. On success the detail cache is refreshed and the
 * entity lists are invalidated (the DynamoDB-backed browse reflects the change
 * immediately).
 */
export function useUpdateEntity(entityId: string) {
  const queryClient = useQueryClient();
  const me = useAuthUser()?.id;
  return useMutation<Entity, Error, UpdateEntityInput>({
    mutationFn: async (input) => {
      const response = await api.patch<ApiResponse<RawEntityListItem>>(
        `entities/${entityId}`,
        input
      );
      const updated = toEntity(response.data);
      // The caller's own write shows in Activity at once.
      recordPendingActivity(queryClient, entityId, {
        kind: 'entity.updated',
        actorId: me,
        changedFields: Object.keys(input),
        coreVersion: updated.coreVersion,
        fromVersion: updated.coreVersion ? updated.coreVersion - 1 : undefined,
        toVersion: updated.coreVersion,
        authoritative: activityFromResponse(response.data),
      });
      return updated;
    },
    onSuccess: (entity) => {
      queryClient.setQueryData(entityKeys.detail(entity.id), entity);
      void queryClient.invalidateQueries({ queryKey: entityKeys.lists() });
      void queryClient.invalidateQueries({ queryKey: entityKeys.custom('facets') });
    },
    onError: (error) => {
      logger.error('[Entity] Update failed', { message: error.message });
    },
  });
}

/**
 * Soft-delete a canonical entity (`DELETE /entities/{id}` → 204). On success the
 * detail cache is dropped and the entity lists are invalidated so the entity
 * disappears from browse immediately.
 */
export function useDeleteEntity() {
  const queryClient = useQueryClient();
  return useMutation<void, Error, string>({
    mutationFn: async (entityId) => {
      await api.delete(`entities/${entityId}`);
    },
    onSuccess: (_data, entityId) => {
      markEntitiesRemoved(queryClient, [entityId]);
      void queryClient.invalidateQueries({
        predicate: (query) => isAuthoritativeBrowseQuery(query.queryKey),
      });
      void queryClient.invalidateQueries({ queryKey: entityKeys.custom('facets') });
    },
    onError: (error) => {
      logger.error('[Entity] Delete failed', { message: error.message });
    },
  });
}

/** Per-entity outcome of `POST /entities/bulk/delete`. */
export interface BulkDeleteEntityResult {
  entityId: string;
  result: 'deleted' | 'notFound' | 'rejected' | 'notAttempted';
  code?: string;
  message?: string;
}

export interface BulkDeleteEntitiesResponse {
  deleted: number;
  failed: number;
  notAttempted: number;
  results: BulkDeleteEntityResult[];
}

export const MAX_BULK_DELETE_ENTITIES = 100;
const MAX_BULK_DELETE_ENTITY_ROUNDS = 4;

/** Resubmit only progressing `notAttempted` ids, bounded to four rounds. */
export async function bulkDeleteEntitiesWithResubmit(
  entityIds: readonly string[],
  post: (ids: string[]) => Promise<BulkDeleteEntitiesResponse>
): Promise<BulkDeleteEntitiesResponse> {
  const uniqueIds = [...new Set(entityIds)];
  const byId = new Map<string, BulkDeleteEntityResult>();
  let pending = uniqueIds;

  for (let round = 0; round < MAX_BULK_DELETE_ENTITY_ROUNDS && pending.length > 0; round++) {
    const response = await post(pending);
    for (const result of response.results ?? []) byId.set(result.entityId, result);
    const next = (response.results ?? [])
      .filter((result) => result.result === 'notAttempted')
      .map((result) => result.entityId);
    if (next.length >= pending.length) break;
    pending = next;
  }

  const results = uniqueIds.map(
    (entityId) =>
      byId.get(entityId) ?? {
        entityId,
        result: 'notAttempted' as const,
        code: 'NOT_ATTEMPTED',
      }
  );
  const deleted = results.filter((result) => result.result === 'deleted').length;
  const notAttempted = results.filter((result) => result.result === 'notAttempted').length;
  return {
    deleted,
    notAttempted,
    failed: results.length - deleted - notAttempted,
    results,
  };
}

function cachedEntityId(value: unknown): string | null {
  if (!value || typeof value !== 'object') return null;
  const candidate = value as { entityId?: unknown; id?: unknown; entityTypeId?: unknown };
  if (typeof candidate.entityId === 'string') return candidate.entityId;
  if (typeof candidate.id === 'string' && typeof candidate.entityTypeId === 'string') {
    return candidate.id;
  }
  return null;
}

function pruneEntityCacheValue(value: unknown, gone: ReadonlySet<string>): unknown {
  if (Array.isArray(value)) {
    return value.filter((item) => {
      const id = cachedEntityId(item);
      return id === null || !gone.has(id);
    });
  }
  if (!value || typeof value !== 'object') return value;

  const object = value as { pages?: unknown[]; entities?: unknown[]; items?: unknown[] };
  let changed = false;
  const next: Record<string, unknown> = { ...(value as Record<string, unknown>) };
  for (const key of ['pages', 'entities', 'items'] as const) {
    const current = object[key];
    if (!Array.isArray(current)) continue;
    const pruned =
      key === 'pages'
        ? current.map((page) => pruneEntityCacheValue(page, gone))
        : (pruneEntityCacheValue(current, gone) as unknown[]);
    if (pruned.length !== current.length || pruned.some((item, index) => item !== current[index])) {
      next[key] = pruned;
      changed = true;
    }
  }
  return changed ? next : value;
}

/**
 * Take entities this client removed (trash, merge, erase) out of every browse cache now, and
 * keep them out while the search projection catches up (see ``recentlyRemoved.ts``).
 */
export function markEntitiesRemoved(queryClient: QueryClient, entityIds: readonly string[]): void {
  if (entityIds.length === 0) return;
  const typeOf = new Map<string, string>();
  for (const [, value] of queryClient.getQueriesData({ queryKey: entityKeys.lists() })) {
    collectTypes(value, typeOf);
  }
  for (const id of entityIds) {
    const detail = queryClient.getQueryData<Entity>(entityKeys.detail(id));
    if (detail?.entityTypeId) typeOf.set(id, detail.entityTypeId);
  }
  const facetEntries = queryClient.getQueriesData<EntityFacets>({
    queryKey: entityKeys.custom('facets'),
  });
  const snapshot = facetEntries.find(([, v]) => v && Array.isArray(v.byType))?.[1];
  recordRemovals(
    entityIds.map((id) => ({ id, type: typeOf.get(id) ?? null })),
    snapshot
  );
  for (const [key, value] of facetEntries) {
    if (value && Array.isArray(value.byType)) queryClient.setQueryData(key, cappedFacets(value));
  }
  pruneDeletedEntitiesFromCaches(queryClient, entityIds);
}

function collectTypes(value: unknown, out: Map<string, string>): void {
  if (Array.isArray(value)) {
    for (const item of value) {
      if (item && typeof item === 'object') {
        const e = item as { id?: unknown; entityTypeId?: unknown };
        if (typeof e.id === 'string' && typeof e.entityTypeId === 'string') {
          out.set(e.id, e.entityTypeId);
        } else collectTypes(item, out);
      }
    }
    return;
  }
  if (!value || typeof value !== 'object') return;
  for (const key of ['pages', 'entities', 'items'] as const) {
    const inner = (value as Record<string, unknown>)[key];
    if (Array.isArray(inner)) collectTypes(inner, out);
  }
}

/** Remove terminal outcomes immediately without refetching projection-backed search. */
export function pruneDeletedEntitiesFromCaches(
  queryClient: QueryClient,
  entityIds: readonly string[]
): void {
  if (entityIds.length === 0) return;
  const gone = new Set(entityIds);
  queryClient.setQueriesData({ queryKey: entityKeys.lists() }, (value: unknown) =>
    pruneEntityCacheValue(value, gone)
  );
  queryClient.setQueriesData({ queryKey: ['search'] }, (value: unknown) =>
    pruneEntityCacheValue(value, gone)
  );
  for (const entityId of gone) {
    queryClient.removeQueries({ queryKey: entityKeys.detail(entityId) });
  }
}

function isAuthoritativeBrowseQuery(queryKey: readonly unknown[]): boolean {
  if (queryKey[0] !== 'entities' || queryKey[1] !== 'list') return false;
  const filters = queryKey[2];
  if (!filters || typeof filters !== 'object') return true;
  const q = (filters as { q?: unknown }).q;
  return typeof q !== 'string' || q.trim() === '';
}

/** Bulk entity delete with bounded resubmission and projection-safe cache updates. */
export function useBulkDeleteEntities() {
  const queryClient = useQueryClient();
  return useMutation<BulkDeleteEntitiesResponse, Error, string[]>({
    mutationFn: (entityIds) =>
      bulkDeleteEntitiesWithResubmit(entityIds, async (ids) => {
        const response = await api.post<ApiResponse<BulkDeleteEntitiesResponse>>(
          'entities/bulk/delete',
          { entityIds: ids }
        );
        return response.data;
      }),
    onSuccess: (data) => {
      const gone = data.results
        .filter((result) => result.result === 'deleted' || result.result === 'notFound')
        .map((result) => result.entityId);
      markEntitiesRemoved(queryClient, gone);
      // DynamoDB browse is authoritative and safe to refresh. q/search caches are
      // projection-backed, so invalidating them here would immediately restore stale rows.
      void queryClient.invalidateQueries({
        predicate: (query) => isAuthoritativeBrowseQuery(query.queryKey),
      });
      void queryClient.invalidateQueries({ queryKey: entityKeys.custom('facets') });
    },
    onError: (error) => {
      logger.error('[Entity] Bulk delete failed', { message: error.message });
    },
  });
}

/**
 * Designate one of the entity's LINKED assets as its primary
 * (`PUT /entities/{id}/primary-asset`). The primary asset drives the entity's
 * resolved `thumbnail` (card media, detail key-art fallback) unless explicit
 * key art overrides it. The server 400s when the asset is not one of the
 * entity's own links.
 *
 * A human override sticks: the automatic lifecycle (first link wins, oldest
 * remaining promoted on unlink) never overwrites an explicitly set primary.
 *
 * **The star always wins (product decision).** Explicit key art normally beats
 * the primary asset in the poster precedence (key art → primary → monogram), so
 * favoriting an asset while key art was set changed nothing visible. When the
 * caller passes `clearKeyArt` (the type's `{namespace, field}`, supplied only
 * when key art is actually set), this also clears that key-art field through the
 * versioned metadata route — so the favorite becomes the poster. Cleared through
 * the real `PATCH …/metadata` path (versioned + grant-checked), not a raw mirror
 * write, so the version store and the display mirror stay consistent. The final
 * entity is re-read because the `PUT` response still carried the (about-to-be-
 * cleared) key-art thumbnail.
 */
export function useSetPrimaryAsset(entityId: string) {
  const queryClient = useQueryClient();
  return useMutation<
    Entity,
    Error,
    { assetId: string; clearKeyArt?: { namespace: string; field: string } | null }
  >({
    mutationFn: async ({ assetId, clearKeyArt }) => {
      await api.put<ApiResponse<RawEntityListItem>>(`entities/${entityId}/primary-asset`, {
        assetId,
      });
      if (clearKeyArt) {
        // Empty string, not null: `resolve_binding` treats an empty/whitespace
        // value as "no key art", which is exactly the clear we want, and the
        // metadata validator accepts a string field.
        await api.patch(`entities/${entityId}/metadata`, {
          [clearKeyArt.namespace]: { [clearKeyArt.field]: '' },
        });
      }
      // Authoritative re-read: the PUT response resolved its thumbnail with key
      // art still in place, so it cannot be trusted to reflect the cleared state.
      const response = await api.get<ApiResponse<RawEntityListItem>>(`entities/${entityId}`);
      return toEntity(response.data);
    },
    onSuccess: (entity) => {
      queryClient.setQueryData(entityKeys.detail(entity.id), entity);
      void queryClient.invalidateQueries({ queryKey: entityKeys.lists() });
    },
    onError: (error) => {
      logger.error('[Entity] Set primary asset failed', { message: error.message });
    },
  });
}

// Entity types (catalog for list sections + the create dialog)

/** One stored piece of art, as the read routes return it. */
export interface EntityArtRecord {
  mediaPath: string;
  slot: string;
  /** The slot's shape, e.g. `"2:3"`. Echoed by the server, not computed here. */
  aspect: string;
  contentType: string;
  width: number;
  height: number;
  origin: 'human' | 'pipeline';
  createdAt: string;
  createdBy?: string;
  sourceAssetId?: string;
  crop?: { x: number; y: number; width: number; height: number };
  attribution?: ArtAttribution;
}

/** `GET /entities/{id}/key-art`. */
interface KeyArtReadResult {
  entityId: string;
  slots: Record<string, EntityArtRecord>;
}

/** One row of the tenant-wide credits list. */
export interface ArtCreditItem extends EntityArtRecord {
  entityId?: string;
  objectKey?: string;
}

/**
 * What `PUT /entities/{id}/key-art/{slot}` returns.
 *
 * `results` carries the governed metadata write's own outcome, which is the half
 * that can succeed-without-applying: a namespace in `review` write mode parks the
 * field write as a `candidate`, so the art is stored but the poster is unchanged.
 */
interface KeyArtWriteResult {
  entityId: string;
  slot: string;
  art?: { mediaPath: string } & Record<string, unknown>;
  complianceStatus?: string;
  results?: { namespace?: string; state?: string; writeMode?: string }[];
}

/**
 * Set an entity's key art from already-baked bytes (presentation-art).
 *
 * The bytes are cropped and encoded in the browser and ride inline as base64. The
 * server stores them in the managed Display bucket, records the provenance, and
 * writes the resulting `/media/display/*` path into the type's key-art field
 * through the governed metadata path — so the namespace and field are resolved
 * server-side from the entity's type rather than sent by the client.
 *
 * This replaces writing the chosen ASSET's `/media/thumb/*` path into that field.
 * The old value was a pointer into the asset plane, which meant the key art
 * changed or vanished when the asset's thumbnail was re-derived or removed, and it
 * left two kinds of value living in one field.
 */
export function useSetEntityKeyArt(entityId: string) {
  const queryClient = useQueryClient();
  return useMutation<
    { entity: Entity; parked: boolean },
    Error,
    {
      baked: BakedArt;
      slot?: ArtSlot;
      /** Set when the art was baked from an asset already in the library. */
      sourceAssetId?: string;
      attribution?: Record<string, unknown>;
    }
  >({
    mutationFn: async ({ baked, slot = DEFAULT_ART_SLOT, sourceAssetId, attribution }) => {
      const written = await api.put<ApiResponse<KeyArtWriteResult>>(
        `entities/${entityId}/key-art/${slot}`,
        {
          imageBase64: baked.imageBase64,
          crop: baked.crop,
          ...(sourceAssetId ? { sourceAssetId } : {}),
          ...(attribution ? { attribution } : {}),
        }
      );
      // A namespace in `review` write mode PARKS the governed field write as a
      // candidate: the art is stored, the request is a 200, and the poster does
      // NOT move. Reporting that as "updated" would tell the caller the opposite
      // of the truth, so it is surfaced distinctly.
      const parked = (written.data?.results ?? []).some((r) => r.state === 'candidate');
      // Authoritative re-read: the art response describes the ART, not the entity,
      // and the card reads the entity's resolved thumbnail.
      const response = await api.get<ApiResponse<RawEntityListItem>>(`entities/${entityId}`);
      return { entity: toEntity(response.data), parked };
    },
    onSuccess: ({ entity }) => {
      queryClient.setQueryData(entityKeys.detail(entity.id), entity);
      queryClient.invalidateQueries({ queryKey: entityKeys.lists() });
    },
    onError: (error) => {
      logger.error('[Entity] Set key art failed', { message: error.message });
    },
  });
}

/**
 * Clear an entity's key art.
 *
 * The stored object is not deleted server-side — it is tagged and reclaimed after
 * the retention window, so an accidental removal is recoverable.
 */
export function useClearEntityKeyArt(entityId: string) {
  const queryClient = useQueryClient();
  return useMutation<Entity, Error, { slot?: ArtSlot } | void>({
    mutationFn: async (vars) => {
      const slot = (vars && 'slot' in vars ? vars.slot : undefined) ?? DEFAULT_ART_SLOT;
      await api.delete(`entities/${entityId}/key-art/${slot}`);
      const response = await api.get<ApiResponse<RawEntityListItem>>(`entities/${entityId}`);
      return toEntity(response.data);
    },
    onSuccess: (entity) => {
      queryClient.setQueryData(entityKeys.detail(entity.id), entity);
      void queryClient.invalidateQueries({ queryKey: entityKeys.lists() });
      void queryClient.invalidateQueries({ queryKey: entityKeys.custom('facets') });
    },
    onError: (error) => {
      logger.error('[Entity] Clear key art failed', { message: error.message });
    },
  });
}

/**
 * The entity's stored presentation art, per slot, including its credit.
 *
 * A separate read from the entity detail rather than a field on it: the
 * attribution block is only needed by the surface that displays a credit, and
 * entity detail is on the hot path for every card and every page open.
 *
 * `enabled` lets a caller skip the request entirely — a page whose art carries no
 * credit to show has nothing to fetch. The art path itself already comes back on
 * the entity's resolved `thumbnail`, so this is strictly the provenance half.
 */
export function useEntityKeyArt(entityId: string | undefined, options?: { enabled?: boolean }) {
  return useQuery({
    queryKey: [...entityKeys.detail(entityId ?? ''), 'key-art'] as const,
    enabled: Boolean(entityId) && options?.enabled !== false,
    queryFn: async () => {
      const response = await api.get<ApiResponse<KeyArtReadResult>>(`entities/${entityId}/key-art`);
      return response.data;
    },
    // A missing credit must never break a page: the art still renders from the
    // entity's own thumbnail, so a failed provenance read degrades to "no credit
    // shown" rather than an error state.
    retry: false,
    staleTime: 5 * 60 * 1000,
  });
}

/**
 * Every attributed image in the tenant — the credits surface.
 *
 * Exists because attribution is an obligation rather than a nicety: one page
 * listing every credit gives it a single auditable home, and answers "what
 * licensed material are we displaying?" without opening every record.
 *
 * The server read is BOUNDED, so `hasMore` may be true. Callers must surface that
 * rather than treating the page as the whole register: understating what the tenant
 * displays is the failure mode a licence obligation actually cares about.
 */
export function useArtCredits(options?: { attributedOnly?: boolean }) {
  const attributedOnly = options?.attributedOnly !== false;
  return useQuery({
    queryKey: ['entities', 'art-credits', attributedOnly] as const,
    queryFn: async () => {
      const response = await api.get<
        ApiResponse<{ items: ArtCreditItem[]; total: number; hasMore?: boolean }>
      >(`entities/art-credits?attributedOnly=${attributedOnly ? 'true' : 'false'}`);
      return response.data;
    },
    staleTime: 60 * 1000,
  });
}

/**
 * The projected half of a type's Schema Service Presentation Block.
 *
 * **Field-role POINTERS, never values.** `titleField` names a field on the
 * type; the entity page resolves it against the entity at render time
 * (`view-renderer/headerBindings.ts`). `color` is authored and unvalidated —
 * the Schema Service permits any string — so it is data to read, not a token to
 * paint. Identity tint comes from `identityHueFor(entityTypeId)`, whose eight
 * hues are the ones the contrast gate covers.
 *
 * `titleField` is the SAME source field the Capabilities Contract exposes as
 * `displayField`. Two names, one field: this is an additive second read path,
 * and the two must never start disagreeing.
 */
export interface EntityTypePresentation {
  titleField?: string;
  subtitleField?: string;
  thumbnailField?: string;
  color?: string;
  /**
   * The ordered summary columns an entity CARD shows.
   *
   * Pointers like the rest, and the ORDER is the author's decision — a consumer that
   * sorts it has thrown away the only thing this field says. Absent when the type named
   * none, which is a real answer and NOT the same as having no Block: a Block carrying
   * only columns is still a Block, and the backend's `is_empty` counts it.
   */
  listColumns?: string[];
  /**
   * The type's one display list (`presentation.fieldDisplay` of its block): list order is the
   * order a detail card draws the fields in, and `show` is `card`, `more` (behind the
   * `＋N more fields` pill) or `hidden`. Absent when the block lists none. Display only: a
   * hidden field is still read, searched and edited through the API.
   */
  fieldDisplay?: FieldDisplayEntry[];
  /**
   * Each field's catalog type and unit by field name, from the type's live version: what a
   * card formats a value from, so a `bytes` field reads as a size whatever it is called.
   * Absent when the read carries none.
   */
  fieldFormats?: Record<string, FieldFormat>;
  /** What a detail card does with a key the block does not name. Absent means `more`. */
  unnamedKeys?: UnnamedKeys;
  /**
   * The type's geo display role — the name of its `geoPoint` field (narrative-location
   * spec §4.1). A POINTER, like every role here: it says which field a counterpart's
   * projected `geo` came from, never a value. Absent for a type with no geo field (a
   * `narrative-location` declares none on purpose), which is exactly the type a
   * relationship-sourced map cannot plot.
   */
  geoField?: string;
}

/** A single entity-type catalog entry from `GET /entities/types`. */
export interface EntityTypeOption {
  /** Stable slug, used as an entity's entityTypeId. */
  id: string;
  /** Singular label (e.g. "Person"). */
  displayName: string;
  /** Plural label used as the list section header (e.g. "People"). */
  pluralDisplayName: string;
  /** Icon hint (iconify name) for the section/card. */
  icon: string;
  /** "system" (built-in) or "tenant" (authored in the Schema Builder). */
  origin: string;
  /**
   * The schema this type is projected from — its GOVERNED NAMESPACE.
   *
   * On the wire since the catalog route was written (`EntityTypeResponse.
   * source_schema_id`, camelCased by the response model) and simply dropped by
   * this mapper until a later review fix. It is what makes a write to
   * one of the type's own fields addressable: the metadata route's top-level keys
   * are NAMESPACES, so `{[sourceSchemaId]: {[field]: value}}` is the only shape
   * that reaches a field of this type through `PATCH /entities/{id}/metadata` —
   * and it is the namespace whose `metadata_grants: write` the route checks.
   *
   * `null` for an UNGOVERNED type (no source schema). A consumer must treat that
   * as "no namespace to write to", never as a key to invent.
   */
  sourceSchemaId: string | null;
  /**
   * The type's Presentation Block, or `null` when it declares none.
   *
   * `null` is load-bearing, not merely absent data: it is the signal the entity
   * page's "no Block → fall back to type-name identity" branch keys off.
   * Never fabricate an empty object here — that would make a type with no Block
   * indistinguishable from one whose roles are all unset.
   */
  presentation: EntityTypePresentation | null;
  /**
   * External ontology terms the type maps to (`omc:NarrativeLocation`) — an interop
   * ANNOTATION read by no runtime rule, shown as an
   * informational chip. Absent when the type declares none, so "declared nothing" has
   * one representation and every older fixture still describes a real catalog entry.
   */
  ontologyRefs?: string[];
}

export interface RawEntityTypePresentation {
  titleField?: string | null;
  subtitleField?: string | null;
  thumbnailField?: string | null;
  color?: string | null;
  listColumns?: unknown;
  fieldDisplay?: unknown;
  unnamedKeys?: unknown;
  geoField?: string | null;
  /** `{ [field name]: { type, unit } }`, beside the display list. */
  fieldFormats?: unknown;
}

const UNIT_NAMES: readonly string[] = FIELD_UNITS;

/**
 * The type read's `fieldFormats` (`{ [name]: { type, unit } }`), narrowed from `unknown`. An
 * entry without a text `type` is dropped; a unit outside the closed set reads as no unit.
 */
export function readFieldFormats(raw: unknown): Record<string, FieldFormat> {
  const formats: Record<string, FieldFormat> = {};
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return formats;
  for (const [name, entry] of Object.entries(raw)) {
    if (!entry || typeof entry !== 'object') continue;
    const { type, unit, valueNames } = entry as {
      type?: unknown;
      unit?: unknown;
      valueNames?: unknown;
    };
    if (typeof type !== 'string' || !type) continue;
    const names = readValueNames(valueNames);
    formats[name] = {
      type,
      unit: typeof unit === 'string' && UNIT_NAMES.includes(unit) ? (unit as FieldUnit) : null,
      ...(Object.keys(names).length > 0 ? { valueNames: names } : {}),
    };
  }
  return formats;
}

interface RawEntityTypeItem {
  id?: string;
  displayName?: string;
  pluralDisplayName?: string;
  icon?: string;
  origin?: string;
  sourceSchemaId?: string | null;
  presentation?: RawEntityTypePresentation | null;
  ontologyRefs?: unknown;
}

const DEFAULT_ENTITY_TYPE_ICON = 'heroicons:cube';

/**
 * Map the wire block onto the view model, dropping the per-field nulls the
 * server sends for roles the block omits (a partial block is still a block).
 * An absent/null block stays `null`.
 */
/**
 * Exported for its own test.
 *
 * `listColumns` is narrowed here from `unknown`, and that narrowing is not observable
 * through any other seam: every consumer takes an already-built `EntityTypePresentation`,
 * so a mapper that silently dropped the field would leave the card model's whole suite
 * green while no card ever showed a column. Testing it needs the function.
 */
export function toPresentation(raw: RawEntityTypePresentation | null | undefined) {
  if (raw == null) return null;
  const presentation: EntityTypePresentation = {};
  if (raw.titleField) presentation.titleField = raw.titleField;
  if (raw.subtitleField) presentation.subtitleField = raw.subtitleField;
  if (raw.thumbnailField) presentation.thumbnailField = raw.thumbnailField;
  if (raw.color) presentation.color = raw.color;
  // Typed `unknown` on the raw shape and narrowed here, for the same reason the backend
  // read is defensive: each entry is used as a BINDING PATH, and a non-string resolves to
  // nothing while still occupying one of the three columns — a blank cell where the author
  // asked for a value. An empty result is left ABSENT rather than set to `[]` so that
  // "named no columns" has one representation on this side too.
  const columns = Array.isArray(raw.listColumns)
    ? raw.listColumns.filter((column): column is string => typeof column === 'string' && !!column)
    : [];
  if (columns.length > 0) presentation.listColumns = columns;
  const fieldDisplay = readFieldDisplay(raw.fieldDisplay);
  if (fieldDisplay.length > 0) presentation.fieldDisplay = fieldDisplay;
  // `more` is the default, so only `hidden` is carried.
  if (readUnnamedKeys(raw.unnamedKeys) === 'hidden') presentation.unnamedKeys = 'hidden';
  if (raw.geoField) presentation.geoField = raw.geoField;
  const fieldFormats = readFieldFormats(raw.fieldFormats);
  if (Object.keys(fieldFormats).length > 0) presentation.fieldFormats = fieldFormats;
  return presentation;
}

/**
 * The type's ontology refs, narrowed from the wire's `unknown`.
 *
 * Exported for its own test, like {@link toPresentation}. Non-strings and blanks are
 * dropped (a chip with no text is not an annotation), and an empty result is `[]` so
 * the caller can leave the key ABSENT — one representation for "declared none".
 */
export function toOntologyRefs(raw: unknown): string[] {
  if (!Array.isArray(raw)) return [];
  return raw.filter((ref): ref is string => typeof ref === 'string' && ref.trim() !== '');
}

function toEntityTypeOption(raw: RawEntityTypeItem): EntityTypeOption {
  const displayName = raw.displayName ?? raw.id ?? '';
  const sourceSchemaId = raw.sourceSchemaId?.trim();
  const ontologyRefs = toOntologyRefs(raw.ontologyRefs);
  return {
    id: raw.id ?? '',
    displayName,
    pluralDisplayName: raw.pluralDisplayName ?? displayName,
    icon: raw.icon ?? DEFAULT_ENTITY_TYPE_ICON,
    origin: raw.origin ?? 'tenant',
    // An empty string collapses to `null`: "no source schema" and "a schema named
    // the empty string" must not be distinguishable downstream.
    sourceSchemaId: sourceSchemaId ? sourceSchemaId : null,
    presentation: toPresentation(raw.presentation),
    ...(ontologyRefs.length > 0 ? { ontologyRefs } : {}),
  };
}

/**
 * Fetch the entity-type catalog (`GET /entities/types`) — the built-in system
 * types merged with any tenant types authored in the Schema Builder. Served by
 * the Entity Service and gated by `entities:read` (an entity-domain
 * permission), so entity readers can load it without Schema Service access.
 * Drives the list sections and the create dialog's type dropdown.
 */
export interface EntityFacetCount {
  entityTypeId: string;
  count: number;
}

export interface EntityFacets {
  total: number;
  byType: EntityFacetCount[];
}

/** One value of a metadata field and how many matching entities hold it. */
export interface EntityFieldValueCount {
  value: string | number | boolean;
  count: number;
}

/** A filterable or sortable metadata field of one entity type, from its schema. */
export interface EntityFieldFacet {
  name: string;
  type: string;
  filterable: boolean;
  sortable: boolean;
  /** Most frequent first, at most 50. Empty for a sort-only field. */
  values: EntityFieldValueCount[];
}

/** `GET /entities/facets?type=` — the type's queryable fields with value counts. */
export interface EntityTypeFieldFacets extends EntityFacets {
  entityType: string;
  /** Entities of the type matching every field filter. */
  matching: number;
  fields: EntityFieldFacet[];
}

export interface EntityCatalogQueryOptions {
  enabled?: boolean;
  tenantId?: string;
  refetchOnMount?: boolean | 'always';
}

export const entityCatalogKey = (tenantId: string) =>
  tenantId ? entityKeys.custom('types', tenantId) : entityKeys.custom('types');
export const entityFacetsKey = (tenantId: string) =>
  tenantId ? entityKeys.custom('facets', tenantId) : entityKeys.custom('facets');

/** Tenant-qualified entity-type catalog query. */
export function useEntityTypes(options: EntityCatalogQueryOptions = {}) {
  const authUser = useAuthUser();
  const tenantId = options.tenantId ?? authUser?.tenantId ?? '';
  const hasExplicitTenant = options.tenantId !== undefined;
  return useQuery<EntityTypeOption[]>({
    queryKey: entityCatalogKey(tenantId),
    // Explicit callers (AppLayout and the browse page) fail closed until tenant
    // resolution. Implicit feature consumers already live below that gate; the
    // empty-key branch keeps their isolated component tests and detached renders
    // on the established active-session cache key.
    enabled: (options.enabled ?? true) && (!hasExplicitTenant || tenantId !== ''),
    queryFn: async () => {
      const response = await api.get<ApiListResponse<RawEntityTypeItem>>('entities/types');
      return response.data.items.map(toEntityTypeOption).filter((t) => t.id);
    },
    staleTime: 5 * 60 * 1000,
    refetchOnMount: options.refetchOnMount,
  });
}

/** Tenant-qualified default-visible entity counts from the search projection. */
export function useEntityFacets(options: EntityCatalogQueryOptions = {}) {
  const authUser = useAuthUser();
  const tenantId = options.tenantId ?? authUser?.tenantId ?? '';
  const hasExplicitTenant = options.tenantId !== undefined;
  return useQuery<EntityFacets>({
    queryKey: entityFacetsKey(tenantId),
    enabled: (options.enabled ?? true) && (!hasExplicitTenant || tenantId !== ''),
    queryFn: async () => {
      const response = await api.get<ApiResponse<EntityFacets>>('entities/facets');
      return cappedFacets(response.data);
    },
    staleTime: 30 * 1000,
    refetchOnMount: options.refetchOnMount,
  });
}

export interface EntityFieldFacetsOptions {
  tenantId?: string;
  /** The one selected entity type; without it there is nothing to ask for. */
  type?: string;
  /** Current field filters. A field's own selection does not narrow its own counts. */
  fields?: Record<string, string[]>;
  lifecycleState?: string;
  enabled?: boolean;
}

/**
 * The selected type's filterable and sortable metadata fields, with value counts under the
 * current field filters. Feeds the Filters panel and the Sort menu.
 */
export function useEntityFieldFacets(options: EntityFieldFacetsOptions) {
  const authUser = useAuthUser();
  const tenantId = options.tenantId ?? authUser?.tenantId ?? '';
  const type = options.type ?? '';
  const fields = options.fields ?? {};
  return useQuery<EntityTypeFieldFacets>({
    queryKey: [...entityFacetsKey(tenantId), 'fields', type, fields, options.lifecycleState],
    enabled: (options.enabled ?? true) && type !== '',
    queryFn: async () => {
      const params = new URLSearchParams({ type });
      if (options.lifecycleState) params.set('lifecycleState', options.lifecycleState);
      appendFieldFilters(params, fields);
      const response = await api.get<ApiResponse<EntityTypeFieldFacets>>(
        `entities/facets?${params.toString()}`
      );
      return response.data;
    },
    staleTime: 30 * 1000,
    placeholderData: (previous) => previous,
  });
}

// Relationships (entity↔entity typed links)

/** A published relationship type (`GET /entities/relationship-types`). */
export interface RelationshipTypeOption {
  /** Stable id / edge label used as `relationshipType` at link time (e.g. `memberOf`). */
  id: string;
  displayName: string;
  reverseLabel: string;
  /** Allowed source entity-type ids (empty = unconstrained). */
  sourceTypes: string[];
  /** Allowed target entity-type ids (empty = unconstrained). */
  targetTypes: string[];
  cardinality: string;
  allowCircular: boolean;
  /**
   * Kind-aware endpoint constraints, keyed `source` /
   * `target`.
   *
   * This is what makes the picker correct rather than merely type-correct. When a
   * contract's two endpoints are both `person` — identity kind is a field, not an
   * entity type — `targetTypes` alone would offer every person in the tenant and
   * then 422 on submit; the constraint says which kind the target must be.
   */
  endpointConstraints: RelationshipEndpointConstraints;
  origin: string;
  /**
   * The LEGAL `(source, target)` type pairings, when the contract restricts them
   *. Absent = any listed source with any listed target,
   * the historical cross product — which is why the key is optional: an older payload,
   * and every contract that never declared pairs, mean the same thing.
   *
   * A picker must narrow by the PAIR rather than by the two lists independently:
   * once `depicts` admits `person → character` beside `location → narrative-location`,
   * the lists alone would offer a location a character, and the server would refuse it
   * with SCHEMA-023.
   */
  endpointPairs?: RelationshipEndpointPair[];
  /** External ontology terms (`omc:Depiction`) — informational, read by no rule. */
  ontologyRefs?: string[];
  /**
   * The fields an EDGE of this type carries, as the
   * contract declares them — what the link dialog offers an input for, and what the server
   * checks a link's values against (`ENT_EDGE_METADATA_INVALID`). Absent when the catalog
   * row predates the field summary: unknown, which is different from "no edge fields".
   */
  edgeFields?: RelationshipEdgeField[];
}

/** One declared edge field of a relationship contract. */
export interface RelationshipEdgeField {
  name: string;
  displayName: string;
  /** The DECLARED type token (`enum`, `date`, `number`, `boolean`, `string` …). */
  type: string;
  /** The closed vocabulary in declared order, or `null` when the field has none. */
  allowedValues: string[] | null;
  required: boolean;
  /** `false` for a field no person may set (stamped by a pair, or system-defined). */
  editable: boolean;
  systemDefined: boolean;
}

/**
 * One legal endpoint pairing. `edgeValues` are the edge field values the linker stamps
 * for this pair (`depictionType: portrayal` for `person → character`) — system-defined,
 * never authored by the client.
 */
export interface RelationshipEndpointPair {
  source: string;
  target: string;
  edgeValues: Record<string, unknown>;
}

/** One endpoint's constraint: allowed values per schema field name. */
export interface RelationshipEndpointConstraint {
  entityTypeId?: string | null;
  fields?: Record<string, string[]>;
}

export type RelationshipEndpointConstraints = Partial<
  Record<'source' | 'target', RelationshipEndpointConstraint>
>;

interface RawRelationshipType {
  id?: string;
  displayName?: string;
  reverseLabel?: string;
  sourceTypes?: string[];
  targetTypes?: string[];
  cardinality?: string;
  allowCircular?: boolean;
  endpointConstraints?: RelationshipEndpointConstraints;
  origin?: string;
  endpointPairs?: unknown;
  ontologyRefs?: unknown;
  edgeFields?: unknown;
}

function isPlainRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

/**
 * The contract's endpoint pairs, narrowed from the wire.
 *
 * Exported for its own test. The list route serialises with `convert_case=False`, so the
 * authored field names inside each pair's `edgeValues` arrive exactly as declared; the
 * pair's own keys (`source`, `target`, `edgeValues`) are spelled for the wire by the
 * response model. `edge_values` is still read, because a service deployed before the model
 * spelled it sent the projection's key verbatim — and `endpointConstraints[].entity_type_id`
 * still arrives that way today.
 *
 * An entry without a string `source` and `target` is DROPPED: a pair that is not here is
 * a combination the client will not offer, which can only make the picker stricter —
 * the safe direction, since the server is the authority either way.
 */
export function toEndpointPairs(raw: unknown): RelationshipEndpointPair[] {
  if (!Array.isArray(raw)) return [];
  const pairs: RelationshipEndpointPair[] = [];
  for (const entry of raw) {
    if (!isPlainRecord(entry)) continue;
    const { source, target } = entry;
    if (typeof source !== 'string' || source === '' || typeof target !== 'string' || !target) {
      continue;
    }
    const values = entry.edgeValues ?? entry.edge_values;
    pairs.push({ source, target, edgeValues: isPlainRecord(values) ? { ...values } : {} });
  }
  return pairs;
}

/**
 * The contract's declared edge fields, narrowed from the wire — or `undefined` when the
 * catalog carries none (`edgeFields: null`, a row projected before the summary existed).
 *
 * Exported for its own test. An entry without a string `name` and `type` is dropped; a
 * vocabulary that is not a list of strings is read as none. Flags default to the
 * permissive side only where that cannot widen what is SENT: `editable` defaults to
 * `false`, so a malformed entry is never offered as an input.
 */
export function toEdgeFields(raw: unknown): RelationshipEdgeField[] | undefined {
  if (!Array.isArray(raw)) return undefined;
  const fields: RelationshipEdgeField[] = [];
  for (const entry of raw) {
    if (!isPlainRecord(entry)) continue;
    const { name, type } = entry;
    if (typeof name !== 'string' || name === '' || typeof type !== 'string' || type === '') {
      continue;
    }
    const values = entry.allowedValues;
    const allowedValues = Array.isArray(values)
      ? values.filter((value): value is string => typeof value === 'string' && value !== '')
      : [];
    fields.push({
      name,
      displayName:
        typeof entry.displayName === 'string' && entry.displayName ? entry.displayName : name,
      type,
      allowedValues: allowedValues.length > 0 ? allowedValues : null,
      required: entry.required === true,
      editable: entry.editable === true,
      systemDefined: entry.systemDefined === true,
    });
  }
  return fields;
}

function toRelationshipType(raw: RawRelationshipType): RelationshipTypeOption {
  const endpointPairs = toEndpointPairs(raw.endpointPairs);
  const ontologyRefs = toOntologyRefs(raw.ontologyRefs);
  const edgeFields = toEdgeFields(raw.edgeFields);
  return {
    id: raw.id ?? '',
    displayName: raw.displayName ?? raw.id ?? '',
    reverseLabel: raw.reverseLabel ?? '',
    sourceTypes: raw.sourceTypes ?? [],
    targetTypes: raw.targetTypes ?? [],
    cardinality: raw.cardinality ?? 'many_to_many',
    allowCircular: raw.allowCircular ?? false,
    endpointConstraints: raw.endpointConstraints ?? {},
    origin: raw.origin ?? 'tenant',
    // Absent rather than `[]` when empty: "declares no pairs" has one representation.
    ...(endpointPairs.length > 0 ? { endpointPairs } : {}),
    ...(ontologyRefs.length > 0 ? { ontologyRefs } : {}),
    ...(edgeFields !== undefined ? { edgeFields } : {}),
  };
}

/**
 * The edge fields a person may set when linking `sourceTypeId → targetTypeId` with this
 * contract: editable, not system-defined, and not stamped by the pair (a pair's
 * `edgeValues` are the platform's to write — `depictionType` on `depicts`).
 */
export function editableEdgeFields(
  relationshipType: RelationshipTypeOption,
  sourceTypeId: string,
  targetTypeId: string | null
): RelationshipEdgeField[] {
  const stamped = new Set(
    Object.keys(
      relationshipType.endpointPairs?.find(
        (pair) => pair.source === sourceTypeId && pair.target === targetTypeId
      )?.edgeValues ?? {}
    )
  );
  return (relationshipType.edgeFields ?? []).filter(
    (field) => field.editable && !field.systemDefined && !stamped.has(field.name)
  );
}

/**
 * The entity types a relationship admits on `endpoint` when the OTHER endpoint is
 * `otherTypeId`, according to its declared pairs — or `null` when it declares none.
 *
 * `null` is load-bearing: it means "no pair restriction, use the raw endpoint list",
 * which is a different answer from `[]` ("pairs are declared and none of them starts
 * from this type" — nothing can be linked). A mirror of the server's
 * `validate_endpoint_pairs`; the server stays the authority (SCHEMA-023), this only
 * keeps a picker from offering a pairing that cannot succeed.
 *
 * @param endpoint - the endpoint being CHOSEN: `'target'` when linking from a source
 *   (the link dialog's only direction today), `'source'` for the reverse.
 */
export function pairedEndpointTypes(
  relationshipType: RelationshipTypeOption,
  endpoint: 'source' | 'target',
  otherTypeId: string
): string[] | null {
  const pairs = relationshipType.endpointPairs;
  if (!pairs || pairs.length === 0) return null;
  const types = new Set<string>();
  for (const pair of pairs) {
    if (endpoint === 'target' && pair.source === otherTypeId) types.add(pair.target);
    if (endpoint === 'source' && pair.target === otherTypeId) types.add(pair.source);
  }
  return [...types];
}

/**
 * Whether an entity satisfies one endpoint's field constraints.
 *
 * A deliberate mirror of the server's check (`domain/relationships.py`) — the
 * server remains the authority and still returns 422, this only keeps the picker
 * from offering a choice that cannot succeed. An entity whose constrained field
 * is *unset* fails, matching the server: a kind-constrained endpoint must not
 * accept an identity whose kind was never established.
 *
 * Only `identityKind` is read off the entity today, because that is the only
 * governed discriminator the list response carries. A constraint on any other
 * field is treated as unsatisfiable-by-this-client and left to the server, which
 * shows up as the candidate being offered and the submit failing — the honest
 * behaviour for a constraint the client cannot evaluate.
 */
export function satisfiesEndpointConstraint(
  relationshipType: RelationshipTypeOption,
  endpoint: 'source' | 'target',
  entity: { identityKind?: IdentityKind }
): boolean {
  const fields = relationshipType.endpointConstraints[endpoint]?.fields;
  if (!fields) return true;
  const allowed = fields.identityKind;
  if (!allowed || allowed.length === 0) return true;
  return entity.identityKind !== undefined && allowed.includes(entity.identityKind);
}

/**
 * Fetch the relationship-type catalog (`GET /entities/relationship-types`) — the
 * system relationship types merged with tenant types projected from the Schema
 * Builder (`scope=relationship`). Drives the entity-detail Link picker and its
 * endpoint constraints. Gated by `entities:read`.
 *
 * @param options.enabled - `false` subscribes WITHOUT fetching, for a caller whose
 *   need for the catalog is conditional (an entity page whose jump-chip badges are
 *   all metadata sections has nothing to derive a direction for). React Query
 *   dedupes observers, so a disabled observer beside an enabled one still receives
 *   the cached data — and on a page where every observer is disabled, no request is
 *   issued at all. Beware the usual v5 trap: a disabled observer reports
 *   `status: 'pending'` forever, so never read `isPending` here as "not landed yet".
 */
export function useRelationshipTypes(options?: { enabled?: boolean }) {
  return useQuery<RelationshipTypeOption[]>({
    queryKey: entityKeys.custom('relationship-types'),
    enabled: options?.enabled ?? true,
    queryFn: async () => {
      const response = await api.get<ApiListResponse<RawRelationshipType>>(
        'entities/relationship-types'
      );
      return response.data.items.map(toRelationshipType).filter((t) => t.id);
    },
    staleTime: 5 * 60 * 1000,
  });
}

/** A typed entity↔entity relationship row (`GET /entities/{id}/relationships`). */
/**
 * Whether the entity at the far end of a link can still be opened: `active`, `trashed`
 * (restorable, opens read-only) or `gone` (purged or never resolvable).
 */
export type LinkedEntityStatus = 'active' | 'trashed' | 'gone';

/** The API's snapshot of one relationship endpoint. Every field may be absent. */
export interface RelationshipEndpointDisplay {
  name?: string | null;
  status?: LinkedEntityStatus | string | null;
}

export interface EntityRelationship {
  relationshipId: string;
  relationshipType: string;
  sourceId: string;
  targetId: string;
  sourceType?: string;
  targetType?: string;
  /** `outgoing` (this entity is the source) or `incoming` (this entity is the target). */
  direction?: string;
  /** Name and lifecycle status of each end; absent on an older API. */
  sourceDisplay?: RelationshipEndpointDisplay | null;
  targetDisplay?: RelationshipEndpointDisplay | null;
  metadata?: Record<string, unknown>;
  createdAt?: string;
  createdBy?: string;
}

const relationshipsKey = (entityId: string) => ['entities', entityId, 'relationships'] as const;

/**
 * List all relationships involving an entity (both directions) —
 * `GET /entities/{id}/relationships`.
 */
export function useEntityRelationships(entityId: string) {
  return useQuery<EntityRelationship[]>({
    queryKey: relationshipsKey(entityId),
    queryFn: async () => {
      const response = await api.get<ApiListResponse<EntityRelationship>>(
        `entities/${entityId}/relationships`
      );
      return response.data.items;
    },
    enabled: !!entityId,
    staleTime: 30 * 1000,
  });
}

// Versioned (schema-governed) namespace metadata

/**
 * One immutable MetaVersion of a namespace's value, as returned by
 * `GET /entities/{id}/metadata/{namespace}/versions`.
 */
export interface EntityMetaVersion {
  version: number;
  value?: Record<string, unknown>;
  origin?: string;
  createdBy?: string;
  createdByRunId?: string;
  executionId?: string;
  /**
   * The ONE provenance stamp recorded on the version — the same contract the asset
   * plane records: actor, verified writer run, generation contributions with every
   * name as it was when written.
   */
  provenance?: Provenance | null;
  confidence?: number | null;
  createdAt?: string;
}

/**
 * Alias pointers + version history for one entity namespace.
 *
 * `entityId` is on the wire (`list_versioned_metadata` puts it there) and was
 * simply missing from this type — added so a consumer holding only
 * the document can still say which entity it belongs to.
 */
export interface EntityNamespaceVersions {
  entityId: string;
  namespace: string;
  aliases: { production: number | null; candidate: number | null };
  latestVersion: number | null;
  versions: EntityMetaVersion[];
}

/**
 * The versions query key for one `(entity, namespace)` pair.
 *
 * Exported because every metadata write and every alias repoint has to
 * invalidate it, and three call sites deriving the same tuple by hand is three
 * chances for one of them to miss.
 */
export const entityNamespaceVersionsKey = (entityId: string, namespace: string) =>
  ['entities', entityId, 'metadata', namespace, 'versions'] as const;

const namespaceVersionsKey = entityNamespaceVersionsKey;

/**
 * Version history + alias pointers for one schema-governed namespace on an
 * entity (`GET /entities/{id}/metadata/{namespace}/versions`).
 *
 * The entity row's `metadata[namespace]` mirror carries the *production* value;
 * this adds which version that is, whether a candidate is being held, and the
 * provenance (which pipeline run wrote it) that the mirror alone cannot show.
 */
export function useEntityNamespaceVersions(
  entityId: string,
  namespace: string,
  options?: SectionQueryOptions
) {
  return useQuery<EntityNamespaceVersions>({
    queryKey: namespaceVersionsKey(entityId, namespace),
    enabled: !!entityId && !!namespace,
    queryFn: async ({ signal }) => {
      const response = await api.get<ApiResponse<EntityNamespaceVersions>>(
        `entities/${entityId}/metadata/${encodeURIComponent(namespace)}/versions`,
        // This read now drives a metadata SECTION (the `⧉ N versions`
        // pill's count comes from `versions.length`), so it carries the
        // per-section abort budget like every other section read — otherwise a
        // hung namespace read would spin on the global 30s Ky timeout instead of
        // landing on `SectionErrorState` with a retry.
        { signal: composeSectionSignal(signal, options?.timeoutMs) }
      );
      return response.data;
    },
    retry: false,
    staleTime: 30 * 1000,
  });
}

/**
 * The governed record for one namespace (`GET /schemas/blocks/by-namespace/{ns}/config`).
 *
 * A namespace IS a block, so this reads the block's governance rather than a
 * separate namespace registry. `scope` says which FAMILY the block serves — `asset`,
 * `entity`, `collection` or `relationship` — all four of which run on the identical
 * block / mount / profile machinery.
 */
export interface MetadataNamespaceRecord {
  namespace: string;
  displayName?: string;
  scope?: string;
  grain?: string;
  versioningEnabled?: boolean;
  promotionPolicy?: { writeMode?: string };
}

/**
 * Resolve a namespace's governed record so the UI can label it with its display
 * name instead of the raw block id it is keyed by. `retry: false` — an
 * unresolvable namespace (ungoverned, or no schemas:read) degrades to the id.
 */
export function useMetadataNamespace(namespace: string) {
  return useQuery<MetadataNamespaceRecord>({
    queryKey: ['schemas', 'namespaces', namespace] as const,
    enabled: !!namespace,
    queryFn: async () => {
      const response = await api.get<ApiResponse<MetadataNamespaceRecord>>(
        `schemas/blocks/by-namespace/${encodeURIComponent(namespace)}/config`
      );
      return response.data;
    },
    retry: false,
    staleTime: 5 * 60 * 1000,
  });
}

// Versioned metadata WRITES + the values-bearing reads

/**
 * One namespace's gate outcome from a user patch (`results[]`).
 *
 * `state: 'candidate'` is the gate having engaged — the write is parked pending
 * review and the production mirror did NOT move. That is not an error, and the
 * UI must say so rather than reporting a failure.
 */
export interface EntityMetadataWriteResult {
  namespace: string;
  version: number | null;
  state: 'production' | 'candidate';
  writeMode?: string;
  versioned?: boolean;
}

/**
 * A successful **user-patch** response from `PATCH /entities/{id}/metadata`.
 *
 * Only `entityId` / `complianceStatus` / `results` are on this form — read
 * `write_entity_metadata` in `backend/src/entities/api/routes/versioned_metadata.py`:
 * `validationErrors`, `effectiveWriteMode`, `gateReason` and `provenanceVerified`
 * belong to the *system-write envelope* response, which the UI never issues.
 * They are typed optional rather than required so this type cannot claim a field
 * the user-patch route does not send (a bare "it carries all five" would pin a
 * wire contract that does not exist).
 */
export interface EntityMetadataPatchResponse {
  entityId: string;
  complianceStatus: string;
  results: EntityMetadataWriteResult[];
  /** System-envelope only — never present on a user patch. */
  validationErrors?: unknown[];
  /** System-envelope only — never present on a user patch. */
  effectiveWriteMode?: string;
  /** System-envelope only — never present on a user patch. */
  gateReason?: string | null;
}

/**
 * Single-field user patch on an entity namespace.
 *
 * The body is `{ [namespace]: { [field]: value } }`, which routes it to
 * `apply_metadata_patch` and its validate → editability → grants → gate path. The
 * system-write envelope is a different shape (`{namespace, value}`) and is not reachable
 * from here.
 *
 * 422 carries field-level `validationErrors` (`ENTITY_VALIDATION_FAILED`); 403 carries the
 * grant message. Nothing is invalidated until the server answers.
 *
 * On success both the namespace and the entity row are invalidated — the version chain moved
 * and so did the row's production mirror, which is what makes the candidate chip and banner
 * appear after a gated save.
 *
 * `namespace` and `field` are both required. A flat `{[key]: scalar}` body would make a
 * presentation field name into a NAMESPACE, since this route's top-level keys are
 * namespaces — grant-checked against a namespace no tenant grants, and versioned as its own
 * chain. See `keyArtWriteTarget` for how the key-art write names its namespace.
 */
export function useUpdateEntityNamespaceField(entityId: string) {
  const queryClient = useQueryClient();
  const me = useAuthUser()?.id;
  return useMutation<
    EntityMetadataPatchResponse,
    Error,
    { namespace: string; field: string; value: unknown }
  >({
    mutationFn: async ({ namespace, field, value }) => {
      const response = await api.patch<ApiResponse<EntityMetadataPatchResponse>>(
        `entities/${encodeURIComponent(entityId)}/metadata`,
        { [namespace]: { [field]: value } }
      );
      const result = response.data.results?.find((r) => r.namespace === namespace);
      recordPendingActivity(queryClient, entityId, {
        kind: 'metadata.written',
        actorId: me,
        namespace,
        changedFields: [field],
        toVersion: result?.version ?? undefined,
        authoritative: activityFromResponse(response.data),
      });
      return response.data;
    },
    onSuccess: (_data, { namespace }) => {
      queryClient.invalidateQueries({ queryKey: namespaceVersionsKey(entityId, namespace) });
      queryClient.invalidateQueries({ queryKey: entityKeys.detail(entityId) });
    },
  });
}

/** One field-level change row from the two-version diff. */
export interface EntityMetadataDiffChange {
  field: string;
  change: 'added' | 'removed' | 'modified';
  oldValue?: unknown;
  newValue?: unknown;
}

/** The `contracts/metadata-diff` document for one entity namespace. */
export interface EntityMetadataDiff {
  namespace: string;
  fromVersion: number;
  toVersion: number;
  changes: EntityMetadataDiffChange[];
}

/**
 * Two-version namespace diff (`GET entities/{id}/metadata/{ns}/diff?from=&to=`).
 *
 * **Grant-gated.** The document carries field VALUES, so the route
 * requires a `write` / `promote` / `rollback` grant on the namespace and answers
 * a plain reader with **403**. That is a designed state, not a fault: the
 * consumer renders the diff-forbidden explanation. `retry: false` so a denial
 * cannot retry-storm.
 *
 * Enabled only once both versions are selected.
 */
export function useEntityMetadataDiff(
  entityId: string,
  namespace: string | null,
  from: number | null,
  to: number | null,
  options?: SectionQueryOptions
) {
  return useQuery<EntityMetadataDiff>({
    queryKey: [
      'entities',
      entityId,
      'metadata',
      namespace ?? '',
      'diff',
      from ?? -1,
      to ?? -1,
    ] as const,
    enabled: entityId !== '' && !!namespace && from != null && to != null,
    queryFn: async ({ signal }) => {
      const params = new URLSearchParams({ from: String(from), to: String(to) });
      const response = await api.get<ApiResponse<EntityMetadataDiff>>(
        `entities/${encodeURIComponent(entityId)}/metadata/${encodeURIComponent(
          namespace as string
        )}/diff?${params.toString()}`,
        { signal: composeSectionSignal(signal, options?.timeoutMs) }
      );
      return response.data;
    },
    retry: false,
    staleTime: 15 * 1000,
  });
}

/** The alias-repoint response shared by promote and rollback. */
export interface EntityMetadataRepointResponse {
  entityId: string;
  namespace: string;
  alias: string;
  version: number;
  previousVersion: number | null;
}

/**
 * Repoint the `production` alias to a version, invalidating the version chain
 * and the entity-row mirror (both moved, atomically, server-side).
 *
 * Shared by promote and rollback because the two differ only in the URL verb and
 * the grant the server checks — writing them twice is how the two invalidation
 * sets drift apart.
 */
function useEntityMetadataRepoint(entityId: string, action: 'promote' | 'rollback') {
  const queryClient = useQueryClient();
  return useMutation<EntityMetadataRepointResponse, Error, { namespace: string; version: number }>({
    mutationFn: async ({ namespace, version }) => {
      const response = await api.post<ApiResponse<EntityMetadataRepointResponse>>(
        `entities/${encodeURIComponent(entityId)}/metadata/${encodeURIComponent(
          namespace
        )}/versions/${version}/${action}`
      );
      return response.data;
    },
    onSuccess: (_data, { namespace }) => {
      queryClient.invalidateQueries({ queryKey: namespaceVersionsKey(entityId, namespace) });
      queryClient.invalidateQueries({ queryKey: entityKeys.detail(entityId) });
    },
  });
}

/**
 * Promote a namespace version to production
 * (`POST entities/{id}/metadata/{ns}/versions/{n}/promote`).
 *
 * Gated server-side by the `promote` grant, and by the namespace's
 * `requireDistinctPromoter` (four-eyes) — which is resolved from the namespace
 * CONFIG server-side and is not on `MetadataNamespaceRecord`, so the client
 * cannot pre-disable this. A four-eyes denial arrives as a 403 whose message the
 * consumer surfaces verbatim.
 */
export function usePromoteEntityMetadataVersion(entityId: string) {
  return useEntityMetadataRepoint(entityId, 'promote');
}

/**
 * Roll production back to a historical namespace version
 * (`POST entities/{id}/metadata/{ns}/versions/{n}/rollback`). Gated server-side
 * by the `rollback` grant, which is a DISTINCT grant from `promote`.
 */
export function useRollbackEntityMetadataVersion(entityId: string) {
  return useEntityMetadataRepoint(entityId, 'rollback');
}

/** Input for creating a typed link (`POST /entities/{id}/relationships`). */
export interface CreateRelationshipInput {
  relationshipType: string;
  targetEntityId: string;
  metadata?: Record<string, unknown>;
}

/**
 * Create a typed relationship with the given entity as the source. On success
 * the entity's relationships list + detail (for `relationshipCount`) are
 * invalidated.
 */
export function useCreateRelationship(entityId: string) {
  const queryClient = useQueryClient();
  const me = useAuthUser()?.id;
  return useMutation<EntityRelationship, Error, CreateRelationshipInput>({
    mutationFn: async (input) => {
      const response = await api.post<ApiResponse<EntityRelationship>>(
        `entities/${entityId}/relationships`,
        input
      );
      recordPendingActivity(queryClient, entityId, {
        kind: 'relationship.added',
        actorId: me,
        related: [{ kind: 'entity', id: input.targetEntityId, role: input.relationshipType }],
        authoritative: activityFromResponse(response.data),
      });
      return response.data;
    },
    onSuccess: (_created, input) => {
      queryClient.invalidateQueries({ queryKey: relationshipsKey(entityId) });
      queryClient.invalidateQueries({ queryKey: entityKeys.detail(entityId) });
      queryClient.invalidateQueries({ queryKey: entityKeys.lists() });
      // The page's group counts come from the context summary and the sections' rows from
      // their own reads: both are re-read so the band, the jump bar chip and the card show
      // the new number together. An earlier unlink's cap is lifted for this type first,
      // since the number may now go up.
      forgetLinkCeilings(entityId, input.relationshipType);
      queryClient.invalidateQueries({ queryKey: contextSummaryKey(entityId) });
      queryClient.invalidateQueries({ queryKey: ['entities', entityId, 'sections'] });
    },
    onError: (error) => {
      logger.error('[Entity] Create relationship failed', { message: error.message });
    },
  });
}

/**
 * Delete (unlink) a relationship from the source side
 * (`DELETE /entities/{id}/relationships/{relationshipId}` → 204).
 */
export function useDeleteRelationship(entityId: string) {
  const queryClient = useQueryClient();
  const me = useAuthUser()?.id;
  return useMutation<void, Error, string>({
    mutationFn: async (relationshipId) => {
      await api.delete(`entities/${entityId}/relationships/${relationshipId}`);
      recordPendingActivity(queryClient, entityId, {
        kind: 'relationship.removed',
        actorId: me,
      });
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: relationshipsKey(entityId) });
      queryClient.invalidateQueries({ queryKey: entityKeys.detail(entityId) });
      queryClient.invalidateQueries({ queryKey: entityKeys.lists() });
    },
    onError: (error) => {
      logger.error('[Entity] Delete relationship failed', { message: error.message });
    },
  });
}

// Identity transitions

/**
 * Evidence authorizing an identity transition — exactly one of two forms.
 *
 * From the UI it is always a review id: a person is deciding. `policyRef` +
 * `runId` is the unattended pipeline's form, and the API rejects a body carrying
 * both. The distinction is not bookkeeping — it is what makes
 * `verificationState: human_confirmed` reachable, because the service enforces
 * that ceiling on the evidence rather than on the caller.
 */
export type IdentityAuthorization = { reviewId: string } | { policyRef: string; runId: string };

export interface PromoteIdentityInput {
  identityKind: IdentityKind;
  /** Optional co-transition: naming a draft is what makes it `active`. */
  lifecycleState?: IdentityLifecycleState;
  authorization: IdentityAuthorization;
}

export interface VerifyIdentityInput {
  verificationState: IdentityVerificationState;
  authorization: IdentityAuthorization;
}

export interface MergeIdentityInput {
  /** The SURVIVING entity's id. The path entity becomes the loser. */
  mergedInto: string;
  authorization: IdentityAuthorization;
}

/**
 * Invalidate everything a transition can change.
 *
 * Broader than the one entity on purpose: a merge alters two rows, and any list
 * that was excluding or including the loser by lifecycle is now wrong. The lists
 * read DynamoDB and are strongly consistent, so a refetch is immediately correct.
 */
function invalidateIdentity(queryClient: ReturnType<typeof useQueryClient>, entity: Entity) {
  queryClient.setQueryData(entityKeys.detail(entity.id), entity);
  queryClient.invalidateQueries({ queryKey: entityKeys.lists() });
  queryClient.invalidateQueries({ queryKey: entityKeys.details() });
}

/** Set or change `identityKind` (`POST /entities/{id}/promote`). */
export function usePromoteIdentity(entityId: string) {
  const queryClient = useQueryClient();
  return useMutation<Entity, Error, PromoteIdentityInput>({
    mutationFn: async (input) => {
      const response = await api.post<ApiResponse<RawEntityListItem>>(
        `entities/${entityId}/promote`,
        input
      );
      return toEntity(response.data);
    },
    onSuccess: (entity) => invalidateIdentity(queryClient, entity),
    onError: (error) => {
      logger.error('[Entity] Promote failed', { message: error.message });
    },
  });
}

/** Set `verificationState` (`POST /entities/{id}/verify`). */
export function useVerifyIdentity(entityId: string) {
  const queryClient = useQueryClient();
  return useMutation<Entity, Error, VerifyIdentityInput>({
    mutationFn: async (input) => {
      const response = await api.post<ApiResponse<RawEntityListItem>>(
        `entities/${entityId}/verify`,
        input
      );
      return toEntity(response.data);
    },
    onSuccess: (entity) => invalidateIdentity(queryClient, entity),
    onError: (error) => {
      logger.error('[Entity] Verify failed', { message: error.message });
    },
  });
}

/**
 * Merge this entity into another (`POST /entities/{id}/merge`).
 *
 * The path entity is the loser and keeps its row, gaining `mergedInto`. Nothing
 * is deleted, so any link that already pointed at it still resolves.
 */
export function useMergeIdentity(entityId: string) {
  const queryClient = useQueryClient();
  return useMutation<Entity, Error, MergeIdentityInput>({
    mutationFn: async (input) => {
      const response = await api.post<ApiResponse<RawEntityListItem>>(
        `entities/${entityId}/merge`,
        input
      );
      return toEntity(response.data);
    },
    onSuccess: (entity) => {
      // The merged entity leaves browse (its lifecycle is now merged).
      markEntitiesRemoved(queryClient, [entityId]);
      invalidateIdentity(queryClient, entity);
    },
    onError: (error) => {
      logger.error('[Entity] Merge failed', { message: error.message });
    },
  });
}

// Appearance rollups and face profiles

/**
 * One folded aggregate for an identity in one dimension.
 *
 * `dimensionType` is `asset` (one row per asset the person appears in) or `tenant`
 * (the deployment-wide total). There is deliberately no global dimension — a
 * cross-tenant total is not something a tenant may read.
 */
export interface IdentityRollup {
  entityId: string;
  dimensionType: string;
  dimensionId: string;
  appearanceCount: number;
  totalScreenTimeMs: number;
  assetCount: number;
  firstSeenAt?: string;
  lastSeenAt?: string;
  /**
   * Fingerprint of the ledger rows this aggregate was folded from. Surfaced so a
   * client comparing two reads can tell a re-fold from a no-op; not for display.
   */
  contributionsHash?: string;
  updatedAt?: string;
}

/** `GET /entities/{id}/rollups` — where this identity appears, and for how long. */
export interface IdentityRollups {
  entityId: string;
  /**
   * The deployment-wide total. Absent — not zero — for an identity that has never
   * appeared, which is the normal state for anyone created by hand rather than by a
   * face run. The response envelope drops nulls, so this arrives as `undefined`.
   */
  tenant?: IdentityRollup;
  /** One row per asset, already ranked by screen time descending. */
  assets: IdentityRollup[];
}

const rollupsKey = (entityId: string) => ['entities', entityId, 'rollups'] as const;

/**
 * Appearance rollups for one identity — `GET /entities/{id}/rollups`.
 *
 * A read of the folded contribution ledger, not a sum over the
 * `appearances.people` lane: the lane says *when* somebody is on screen, and deriving
 * *how much* from it would mean reading every segment of every version of every asset.
 *
 * `retry: false` because a deployment that has never run face analysis has nothing here
 * and the panel's empty state is the right answer — retrying would just delay it.
 */
export function useEntityRollups(entityId: string | null | undefined) {
  const id = entityId ?? '';
  return useQuery<IdentityRollups>({
    queryKey: rollupsKey(id),
    enabled: id !== '',
    queryFn: async () => {
      const response = await api.get<ApiResponse<IdentityRollups>>(`entities/${id}/rollups`);
      return {
        entityId: response.data.entityId ?? id,
        tenant: response.data.tenant,
        assets: response.data.assets ?? [],
      };
    },
    retry: false,
    staleTime: 60 * 1000,
  });
}

/** One identity appearing in an asset — the reverse view of the same rollups. */
export interface AssetPerson {
  entityId: string;
  /**
   * Resolved from the entity row at read time rather than stored on the rollup, so a
   * rename is reflected immediately. Empty when the entity has since been erased — the
   * row is kept nameless rather than dropped, because a missing person makes the
   * screen-time totals not add up.
   */
  name: string;
  identityKind?: IdentityKind;
  verificationState?: IdentityVerificationState;
  lifecycleState?: IdentityLifecycleState;
  appearanceCount: number;
  screenTimeMs: number;
  firstSeenAt?: string;
  lastSeenAt?: string;
}

const assetPeopleKey = (assetId: string) => ['entities', 'asset', assetId, 'rollups'] as const;

/**
 * Who appears in an asset, ranked by screen time —
 * `GET /entities/assets/{assetId}/rollups`.
 *
 * The aggregated counterpart to the `appearances.people` segment lane, which the asset
 * detail timeline already renders on its own. This answers "who is in this asset", which
 * the lane can only answer by reading and grouping every row.
 *
 * An empty list is the correct and common answer — most of a library has no faces in it
 * — so this is never an error state.
 */
export function useAssetPeople(assetId: string | null | undefined) {
  const id = assetId ?? '';
  return useQuery<AssetPerson[]>({
    queryKey: assetPeopleKey(id),
    enabled: id !== '',
    queryFn: async () => {
      const response = await api.get<ApiResponse<{ items?: AssetPerson[] }>>(
        `entities/assets/${id}/rollups`
      );
      return (response.data.items ?? []).map((row) => ({
        ...row,
        name: row.name ?? '',
        identityKind: narrow(row.identityKind, IDENTITY_KINDS),
        verificationState: narrow(row.verificationState, IDENTITY_VERIFICATION_STATES),
        lifecycleState: narrow(row.lifecycleState, IDENTITY_LIFECYCLE_STATES),
      }));
    },
    retry: false,
    staleTime: 60 * 1000,
  });
}

/** One stored face template on an identity (`GET /entities/{id}/faces`). */
export interface IdentityFace {
  faceId: string;
  collectionId: string;
  faceModelVersion: string;
  status: string;
  indexedAt: string;
  sourceAssetId: string;
  sourceRepresentationId?: string;
  /** Where in the source asset the crop was taken from, in milliseconds. */
  frameTimeMs?: number;
  boundingBox?: Record<string, number>;
  /** Derived-bucket key of the crop. Resolve to a signed URL before rendering. */
  cropKey?: string;
  attachedBy?: Record<string, unknown>;
  /**
   * What authorised the attachment — a `reviewId` (a person decided) or a `policyRef`
   * (an unattended run did, under a named policy). This is the provenance required
   * on every stored biometric, so it is surfaced rather than hidden.
   */
  authorizedBy?: Record<string, unknown>;
}

/** `GET /entities/{id}/faces` — the identity's stored vectors. */
export interface IdentityFaces {
  entityId: string;
  faceCount: number;
  /**
   * The index this identity's faces live in — its "home", fixed on first attachment.
   * Empty until a face has been stored. A tenant with a single index never needs to
   * show it; see `FaceCollection.indexCount`.
   */
  homeIndexSlug: string;
  homeIndexDisplayName: string;
  items: IdentityFace[];
}

const facesKey = (entityId: string) => ['entities', entityId, 'faces'] as const;

/**
 * The face templates stored for one identity — `GET /entities/{id}/faces`.
 *
 * Unlike the attach route this read is NOT gated on `faces.enrollment_enabled`: reading
 * what exists is not storage, and the set matters most precisely when enrollment has
 * been turned off — it is what an erasure has to clear.
 */
export function useEntityFaces(entityId: string | null | undefined) {
  const id = entityId ?? '';
  // The route needs `entities.faces:read`, which the built-in Viewer lacks. Without the
  // grant no request is made (a disabled query), so the console shows no 403 and every
  // caller sees an idle query with no data, never an error.
  const { canRead } = useEntityFacePermissions();
  return useQuery<IdentityFaces>({
    queryKey: facesKey(id),
    enabled: id !== '' && canRead,
    queryFn: async () => {
      const response = await api.get<ApiResponse<IdentityFaces>>(`entities/${id}/faces`);
      return {
        entityId: response.data.entityId ?? id,
        faceCount: response.data.faceCount ?? 0,
        homeIndexSlug: response.data.homeIndexSlug ?? '',
        homeIndexDisplayName: response.data.homeIndexDisplayName ?? '',
        items: response.data.items ?? [],
      };
    },
    retry: false,
    staleTime: 60 * 1000,
  });
}

/**
 * One evidence binding on an identity — the
 * modality-generic generalization of a stored face: a celebrity recognition id, a
 * voice vector address, each with the same provenance pair the face rows carry.
 */
export interface EvidenceBinding {
  /** `face` | `voice` | `celebrity` — a closed vocabulary on the service side. */
  modality: string;
  /** The canonical pointer key — what `GET /entities/by-evidence` resolves. */
  evidenceKey: string;
  /** The typed pointer, per modality (e.g. `{provider, celebrity_id}`). */
  pointer: Record<string, string>;
  status: string;
  attachedAt: string;
  sourceAssetId?: string;
  attachedBy?: Record<string, unknown>;
  /**
   * What authorised the binding — a `reviewId` (a person decided) or a `policyRef`
   * (an unattended run did, under a named policy). Same contract as stored faces.
   */
  authorizedBy?: Record<string, unknown>;
}

/** `GET /entities/{id}/evidence` — the identity's evidence view, all modalities. */
export interface EntityEvidence {
  entityId: string;
  items: EvidenceBinding[];
  /** Face summary riding along so "what backs this identity" is one call. */
  faceCount: number;
  faceCollectionId: string;
}

const evidenceKey = (entityId: string) => ['entities', entityId, 'evidence'] as const;

/**
 * The evidence bindings on one identity — `GET /entities/{id}/evidence`.
 *
 * Like the faces read, this is NOT gated on any enrollment flag: reading what exists
 * is not storage, and the set matters most precisely to somebody auditing what an
 * erasure would clear.
 */
export function useEntityEvidence(entityId: string | null | undefined) {
  const id = entityId ?? '';
  return useQuery<EntityEvidence>({
    queryKey: evidenceKey(id),
    enabled: id !== '',
    queryFn: async () => {
      const response = await api.get<ApiResponse<EntityEvidence>>(`entities/${id}/evidence`);
      return {
        entityId: response.data.entityId ?? id,
        items: response.data.items ?? [],
        faceCount: response.data.faceCount ?? 0,
        faceCollectionId: response.data.faceCollectionId ?? '',
      };
    },
    retry: false,
    staleTime: 60 * 1000,
  });
}

/**
 * `GET /entities/settings/voiceprints` — the tenant voiceprint switch.
 * `effective` is the stored switch narrowed by the
 * deployment's voice enrollment flag; it is what decides whether voiceprints persist.
 */
export interface VoiceprintSettings {
  voiceprints: 'off' | 'hour_only' | 'persistent' | string;
  voiceprintRetentionDays: number | null;
  effective: 'off' | 'hour_only' | 'persistent' | string;
  enrollmentEnabled: boolean;
}

const voiceprintSettingsKey = ['entities', 'settings', 'voiceprints'] as const;

export function useVoiceprintSettings() {
  return useQuery<VoiceprintSettings>({
    queryKey: voiceprintSettingsKey,
    queryFn: async () => {
      const response = await api.get<ApiResponse<VoiceprintSettings>>(
        'entities/settings/voiceprints'
      );
      return response.data;
    },
    retry: false,
    staleTime: 5 * 60 * 1000,
  });
}

/**
 * `GET /entities/voices/labels` — who each hour speaker of an asset is NOW: the voice registry follows merges to the current global speaker and its bound
 * person, so a binding or rename made today names every earlier turn without a lane write.
 * `speakers` is keyed `"{speakerAssignmentId}/{speaker}"`; `persons` answers the turn rows'
 * own `personId`s (at most 50). No vectors, no scores.
 */
export interface VoiceLabels {
  voiceMatching: boolean;
  speakers: Record<
    string,
    {
      status: 'active' | 'deleted' | string;
      globalSpeakerId?: string | null;
      number?: number | null;
      personId?: string | null;
      personName?: string | null;
    }
  >;
  persons: Record<
    string,
    {
      status: 'active' | 'deleted' | 'erased' | string;
      name?: string | null;
      resolvedId?: string | null;
    }
  >;
}

/** The labels read accepts at most this many person ids. */
export const VOICE_LABELS_MAX_PERSONS = 50;

export function useVoiceLabels(
  assetId: string | null | undefined,
  personIds: readonly string[],
  options?: { enabled?: boolean }
) {
  const id = assetId ?? '';
  const ids = [...new Set(personIds)].sort().slice(0, VOICE_LABELS_MAX_PERSONS);
  return useQuery<VoiceLabels>({
    queryKey: ['entities', 'voices', 'labels', id, ids.join(',')],
    enabled: (options?.enabled ?? true) && id !== '',
    queryFn: async () => {
      const params = new URLSearchParams({ assetId: id });
      if (ids.length > 0) params.set('personIds', ids.join(','));
      try {
        const response = await api.get<ApiResponse<VoiceLabels>>(
          `entities/voices/labels?${params.toString()}`
        );
        return {
          voiceMatching: response.data?.voiceMatching ?? false,
          speakers: response.data?.speakers ?? {},
          persons: response.data?.persons ?? {},
        };
      } catch (error) {
        // The reader falls back to the rows' own fields, so a failed read is not an error
        // the user can act on.
        logger.warn('[Entity] Reading voice labels failed', {
          assetId: id,
          message: error instanceof Error ? error.message : String(error),
        });
        throw error;
      }
    },
    retry: false,
    staleTime: 60 * 1000,
  });
}

/**
 * `GET /entities/faces/labels` — who each hour face of an asset is NOW:
 * the face-cluster registry follows merges to the current global face and its bound person.
 * `faces` is keyed `"{faceAssignmentId}/{hourFaceId}"`; `persons` answers the rows' own
 * `personId`s (at most 50). `faceMatching` is false unless the tenant's face switch is
 * `persistent`, in which case a face-derived person is not shown. No vectors, no scores.
 */
export interface FaceLabels {
  faceMatching: boolean;
  faces: Record<
    string,
    {
      status: 'active' | 'deleted' | string;
      globalFaceId?: string | null;
      number?: number | null;
      personId?: string | null;
      personName?: string | null;
      boundVia?: string | null;
    }
  >;
  persons: VoiceLabels['persons'];
}

/** The face labels read accepts at most this many person ids. */
export const FACE_LABELS_MAX_PERSONS = 50;

export function useFaceLabels(
  assetId: string | null | undefined,
  personIds: readonly string[],
  options?: { enabled?: boolean }
) {
  const id = assetId ?? '';
  const ids = [...new Set(personIds)].sort().slice(0, FACE_LABELS_MAX_PERSONS);
  return useQuery<FaceLabels>({
    queryKey: ['entities', 'faces', 'labels', id, ids.join(',')],
    enabled: (options?.enabled ?? true) && id !== '',
    queryFn: async () => {
      const params = new URLSearchParams({ assetId: id });
      if (ids.length > 0) params.set('personIds', ids.join(','));
      try {
        const response = await api.get<ApiResponse<FaceLabels>>(
          `entities/faces/labels?${params.toString()}`
        );
        return {
          faceMatching: response.data?.faceMatching ?? false,
          faces: response.data?.faces ?? {},
          persons: response.data?.persons ?? {},
        };
      } catch (error) {
        // The lane falls back to the rows' own fields, so a failed read is not an error the
        // user can act on.
        logger.warn('[Entity] Reading face labels failed', {
          assetId: id,
          message: error instanceof Error ? error.message : String(error),
        });
        throw error;
      }
    },
    retry: false,
    staleTime: 60 * 1000,
  });
}

/**
 * `GET /entities/{id}/voices` — the voice-registry clusters bound to a person: how and when each was bound, its stored-sample count, and every hour speaker it
 * was heard as (newest first). The turns of an hour speaker are rows of that hour's
 * `audio.speaker-turns` lane keyed `speakerAssignmentId` + `speaker`.
 */
export interface PersonVoiceAppearance {
  hourAssetId: string;
  sourceAssetId?: string | null;
  assignmentId: string;
  hourSpeakerId: string;
  heardAt?: string | null;
  sentences?: number | null;
  speechMs?: number | null;
  sampleStored: boolean;
}

export interface PersonVoiceCluster {
  globalSpeakerId: string;
  number: number;
  status: string;
  /** `card` (a name card, in a pipeline) or `confirmed` (a reviewer). */
  boundVia?: string | null;
  boundAt?: string | null;
  firstHeardAt?: string | null;
  lastHeardAt?: string | null;
  sampleCount: number;
  sentences: number;
  speechMs: number;
  appearanceCount: number;
  appearances: PersonVoiceAppearance[];
  appearancesTruncated: boolean;
}

const personVoicesKey = (entityId: string) => ['entities', 'voices', 'person', entityId] as const;

export function usePersonVoices(
  entityId: string | null | undefined,
  options?: { enabled?: boolean }
) {
  const id = entityId ?? '';
  return useQuery<PersonVoiceCluster[]>({
    queryKey: personVoicesKey(id),
    enabled: (options?.enabled ?? true) && id !== '',
    queryFn: async () => {
      const response = await api.get<ApiResponse<{ items?: PersonVoiceCluster[] }>>(
        `entities/${encodeURIComponent(id)}/voices`
      );
      return response.data?.items ?? [];
    },
    retry: false,
    staleTime: 60 * 1000,
  });
}

/**
 * Unbind a voice cluster from its person — `POST /entities/voices/{id}/person` with
 * `personId: null`. The cluster and its samples stay; it simply names nobody until a card
 * or a reviewer binds it again.
 */
export function useUnbindVoice(entityId: string) {
  const queryClient = useQueryClient();
  return useMutation<void, Error, string>({
    mutationFn: async (globalSpeakerId) => {
      await api.post(`entities/voices/${encodeURIComponent(globalSpeakerId)}/person`, {
        personId: null,
      });
    },
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: personVoicesKey(entityId) });
      void queryClient.invalidateQueries({ queryKey: ['entities', 'voices', 'labels'] });
    },
    onError: (error) => {
      logger.error('[Entity] Unbinding a voice failed', { message: error.message });
    },
  });
}

/**
 * "Remove voice data" — `DELETE /entities/{id}/evidence/voice`. Detaches every voice
 * binding of the person, deletes their stored voiceprints and deletes every voice-registry
 * cluster bound to them; the evidence and voice reads are refreshed so the section shows
 * what remains (deactivated rows).
 */
export function useRemoveVoiceEvidence(entityId: string) {
  const queryClient = useQueryClient();
  return useMutation<{ removed: number }, Error, void>({
    mutationFn: async () => {
      const response = await api.delete<ApiResponse<{ removed: number }>>(
        `entities/${entityId}/evidence/voice`
      );
      return { removed: response.data?.removed ?? 0 };
    },
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: evidenceKey(entityId) });
      void queryClient.invalidateQueries({ queryKey: personVoicesKey(entityId) });
      void queryClient.invalidateQueries({ queryKey: ['entities', 'voices', 'labels'] });
    },
    onError: (error) => {
      logger.error('[Entity] Removing voice data failed', { message: error.message });
    },
  });
}

/** `GET /entities/face-collection` — the tenant's persistent face collection. */
export interface FaceCollection {
  collectionId: string;
  /**
   * False, with an id still present, when nobody has been enrolled yet: the collection
   * is created lazily on first attachment. Treat this as "empty tenant", never as an
   * error — the two are different states and the API keeps them apart on purpose.
   */
  exists: boolean;
  /** Whether this deployment stores face vectors at all (`faces.enrollment_enabled`). */
  enrollmentEnabled: boolean;
  status?: string;
  faceModelVersion?: string;
  faceCount?: number;
  createdAt?: string;
  /**
   * How many face indexes (default + custom) the tenant has. The indexes themselves are
   * platform-managed; this count is what lets an identity's home index be called out
   * only when there is more than one place it could be.
   */
  indexCount?: number;
}

/**
 * Resolve the tenant's face collection — `GET /entities/face-collection`.
 *
 * Raises when `faces.enabled` is off for the deployment, which is why `retry: false`:
 * that is a configuration answer, not a transient one, and a caller should render "face
 * matching is not enabled here" rather than a spinner that never resolves.
 */
export function useFaceCollection() {
  return useQuery<FaceCollection>({
    queryKey: entityKeys.custom('face-collection'),
    queryFn: async () => {
      const response = await api.get<ApiResponse<FaceCollection>>('entities/face-collection');
      return response.data;
    },
    retry: false,
    staleTime: 5 * 60 * 1000,
  });
}

/**
 * `GET /entities/{id}/faces/appearances` — where a person's face was
 * seen (live hours and VoD assets: the members of the global faces bound to them, then each
 * stored face's source asset, newest first, paged), the global faces bound to them, each
 * stored face's source, and the tenant's effective face mode. No vectors, no scores.
 */
export type FaceSource = 'card' | 'review' | 'unattended' | 'voice';

export interface PersonFaceCluster {
  globalFaceId: string;
  number: number;
  status: string;
  /** `card`, `confirmed` (a reviewer) or `voice`. */
  boundVia?: string | null;
  boundAt?: string | null;
}

export interface PersonFaceAppearance {
  scopeAssetId: string;
  sourceAssetId?: string | null;
  seenAt?: string | null;
  /** `registry` (a bound global face was seen here) or `enrolled` (a stored face's source). */
  via: 'registry' | 'enrolled' | string;
  globalFaceId?: string | null;
  number?: number | null;
}

export interface PersonFaceAppearancesPage {
  entityId: string;
  mode: 'off' | 'hour_only' | 'persistent' | string;
  clusters: PersonFaceCluster[];
  faceSources: Record<string, FaceSource | string>;
  items: PersonFaceAppearance[];
  nextCursor?: string | null;
}

const faceAppearancesKey = (entityId: string) =>
  ['entities', entityId, 'faces', 'appearances'] as const;

export function useFaceAppearances(entityId: string | null | undefined) {
  const id = entityId ?? '';
  return useInfiniteQuery({
    queryKey: faceAppearancesKey(id),
    enabled: id !== '',
    initialPageParam: '',
    queryFn: async ({ pageParam }) => {
      const params = new URLSearchParams({ pageSize: '20' });
      if (pageParam) params.set('cursor', pageParam);
      const response = await api.get<ApiResponse<PersonFaceAppearancesPage>>(
        `entities/${encodeURIComponent(id)}/faces/appearances?${params.toString()}`
      );
      return response.data;
    },
    getNextPageParam: (last: PersonFaceAppearancesPage) => last.nextCursor || undefined,
    retry: false,
    staleTime: 60 * 1000,
  });
}

/**
 * "Remove face data" — `DELETE /entities/{id}/evidence/face`. Deactivates
 * every stored face of the person (identification stops matching them at once) and deletes
 * every global face bound to them, with its vectors and crops. The person stays; a face seen
 * again later starts a new unnamed global face.
 */
export function useRemoveFaceEvidence(entityId: string) {
  const queryClient = useQueryClient();
  return useMutation<{ facesRemoved: number; faceClustersDeleted: number }, Error, void>({
    mutationFn: async () => {
      const response = await api.delete<
        ApiResponse<{ facesRemoved?: number; faceClustersDeleted?: number }>
      >(`entities/${encodeURIComponent(entityId)}/evidence/face`);
      return {
        facesRemoved: response.data?.facesRemoved ?? 0,
        faceClustersDeleted: response.data?.faceClustersDeleted ?? 0,
      };
    },
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: facesKey(entityId) });
      void queryClient.invalidateQueries({ queryKey: faceAppearancesKey(entityId) });
      void queryClient.invalidateQueries({ queryKey: evidenceKey(entityId) });
      void queryClient.invalidateQueries({ queryKey: ['entities', 'faces', 'labels'] });
    },
    onError: (error) => {
      logger.error('[Entity] Removing face data failed', { message: error.message });
    },
  });
}

// Entity-view runtime reads (the page-open fan-out)

/**
 * Per-section fetch budget. The global Ky timeout is 30s, which is far
 * too long for a *degraded section* — a section that has not answered in 8s has
 * failed as far as the page is concerned, and the user should get a retry
 * affordance rather than a spinner. Applied per section query, never
 * page-wide: a timed-out section shows its own error/retry state and its
 * siblings and the page are untouched.
 */
export const SECTION_FETCH_TIMEOUT_MS = 8_000;

/**
 * The per-section abort signal.
 *
 * The `timeoutMs` argument exists so the timeout PATH is testable without a
 * real 8-second wait (`AbortSignal.timeout` uses a native timer that fake
 * timers do not advance). Production callers pass nothing and get the budget.
 */
export function sectionTimeoutSignal(timeoutMs: number = SECTION_FETCH_TIMEOUT_MS): AbortSignal {
  return AbortSignal.timeout(timeoutMs);
}

/**
 * The signal a section read actually carries: React Query's own signal composed
 * with the per-section timeout budget.
 *
 * Passing only `sectionTimeoutSignal()` would silently DROP React Query's
 * signal, and with it every cancellation RQ owns — unmount, query-key change,
 * `cancelQueries`. A section abandoned mid-flight would keep its request alive
 * until the 8s budget expired. Both abort paths have to reach the fetch, so they
 * are composed.
 *
 * `AbortSignal.any` is the composition primitive (Chrome 116+ / Node 20+). Older
 * engines and partial jsdom builds may not have it, and a missing API must never
 * throw at fetch time: it degrades to the timeout signal alone, which is the
 * previous behaviour rather than a regression.
 */
export function composeSectionSignal(
  querySignal: AbortSignal | undefined,
  timeoutMs?: number
): AbortSignal {
  const timeout = sectionTimeoutSignal(timeoutMs);
  if (!querySignal) return timeout;
  const anyOf = (AbortSignal as unknown as { any?: (signals: AbortSignal[]) => AbortSignal }).any;
  if (typeof anyOf !== 'function') return timeout;
  try {
    return anyOf.call(AbortSignal, [querySignal, timeout]);
  } catch {
    return timeout;
  }
}

/** Per-section query overrides. Deliberately NOT part of the query key. */
export interface SectionQueryOptions {
  /** Abort budget override — testing seam, see {@link sectionTimeoutSignal}. */
  timeoutMs?: number;
  /**
   * An extra gate, ANDed with the hook's own.
   *
   * `false` holds the read WITHOUT changing the query key, which is the difference
   * that matters: a caller that is not ready yet (a relationship
   * section, waiting for the relationship-type catalog to decide its `direction`)
   * must not fire a request against a param set it is about to replace. Passing a
   * placeholder param instead would create a real, distinct query key and leave a
   * dead cache entry behind.
   *
   * Remember what a held query looks like: a disabled React Query v5 query sits at
   * `status: 'pending'` / `fetchStatus: 'idle'` forever, so `isPending` alone can
   * never mean "answered with nothing".
   */
  enabled?: boolean;
}

/** The view echo carried by the context summary (`{scope, entityType, version}`). */
export interface ContextSummaryViewEcho {
  entityType: string | null;
  scope: string | null;
  version: number | null;
  rung: string;
}

/** The named actor that made a link. See {@link RelationshipSectionRow.linkedBy}. */
export interface RelationshipLinkedBy {
  /** `user` | `api_key` | `pipeline` | `agent` | `service` | `system` | `connector`. */
  type: string;
  id: string;
  /** The pipeline's or agent's name at write time; empty for a person or the system. */
  name: string;
  /** The pipeline run that made the link, when there was one; otherwise empty. */
  executionId: string;
}

/** One `(relationshipType, direction)` count row. */
export interface ContextSummaryRelationshipCount {
  relationshipType: string;
  direction: string;
  count: number;
}

/** Per-assetType asset counts plus the total. */
export interface ContextSummaryAssetCounts {
  total: number;
  byType: Array<{ assetType: string; count: number }>;
}

/** One hierarchy-contract ancestry chain (nearest parent first). */
export interface ContextSummaryAncestry {
  relationshipType: string;
  truncated: boolean;
  chain: Array<{
    entityId: string;
    title: string | null;
    entityTypeId: string | null;
    tombstone: boolean;
  }>;
}

/**
 * One entry of the server-evaluated action set.
 *
 * The server has ALREADY applied the intersection — platform authorization ∩ the
 * author's visibility rules ∩ workflow existence — so an entry's presence IS the
 * permission to offer it. Nothing on the client re-derives that, and there is
 * deliberately no "withheld" variant: a slot that failed any term is absent, never
 * present-and-disabled, because a disabled control makes a claim about why.
 *
 * `slotId` is a render key, not a capability token. See
 * `contracts/entity-context-summary/`.
 */
export interface ContextSummaryActionSlot {
  slotId: string;
  placement: 'header' | 'section' | 'row' | 'selection';
  actionType: 'workflow-trigger';
  workflowId: string;
  /** Author-entered; absent when none was bound (fall back to `workflowId`). */
  label?: string;
  /** Present for `section` / `row` / `selection`; absent for `header`. */
  sectionId?: string;
}

/**
 * `GET entities/{id}/context-summary` — the page-open aggregation
 * (`contracts/entity-context-summary/`). Server-evaluated action booleans are
 * fail-closed: an absent key means the affordance was not evaluated, so it must
 * not render.
 *
 * `actionSlots` is the per-slot half of the same rule and is optional HERE while being
 * required by the contract — the two are not in conflict. The contract governs what a
 * current deployment sends; this type governs what a renderer may assume it received,
 * and a client that assumed the key was present would throw against any deployment that
 * predates action slots. Fail-closed absorbs the difference: `undefined` and `[]` both mean
 * "offer nothing".
 */
export interface ContextSummary {
  entityId: string;
  entityType: string | null;
  view: ContextSummaryViewEcho;
  counts: {
    relationships: ContextSummaryRelationshipCount[];
    assets: ContextSummaryAssetCounts;
  };
  ancestry: ContextSummaryAncestry[];
  actions: Record<string, boolean>;
  actionSlots?: ContextSummaryActionSlot[];
}

/** Shared paging/sort params for both section reads. */
export interface SectionPagingParams {
  /** Rows per page — server default 25, max 100 (out of range is a 400). */
  pageSize?: number;
  cursor?: string;
  sort?: 'createdAt' | 'title';
  order?: 'asc' | 'desc';
}

/** `GET entities/{id}/sections/relationships` params. */
export interface RelationshipSectionParams extends SectionPagingParams {
  relationshipType: string;
  direction: 'incoming' | 'outgoing';
  /**
   * Restrict rows to counterparts of these entity types — the View Definition's
   * `relationshipProfile.counterpartTypes`. A relationship type may legally reach
   * several types (`mentions` -> person | organization | location | topic); a
   * section usually wants one. Sent comma-joined; absent means no filter.
   */
  counterpartTypes?: readonly string[];
  /**
   * One further hop (`relationshipProfile.via`). Sent as `viaRelationshipType` +
   * `viaDirection`; the server follows it from each first-hop counterpart and returns
   * the second hop's edges, each carrying the intermediate as `via`.
   */
  via?: { relationshipType: string; direction: 'incoming' | 'outgoing' };
  /**
   * Fields of each COUNTERPART to carry on its row as `counterpart.fields`: the names a
   * relationship table's `target` and `length` columns read. Sent comma-joined; absent
   * means none. At most 24 plain field names (more, or anything else, is a 400).
   */
  targetFields?: readonly string[];
}

/** `GET entities/{id}/sections/assets` params (all filters optional). */
export interface AssetSectionParams extends SectionPagingParams {
  assetType?: string;
  predicates?: Record<string, string | number | boolean>;
  /** Word search over the asset's title and string predicate values. */
  search?: string;
}

/** One relationship-section row. `counterpart.tombstone` rows still render. */
export interface RelationshipSectionRow {
  relationshipId: string;
  relationshipType: string;
  direction: string;
  counterpart: {
    entityId: string;
    title: string | null;
    subtitle?: string | null;
    /**
     * The counterpart's description, when the section route supplies one. The relationship
     * projection's display snapshot carries none; the route reads it off the counterpart's
     * own row for interview and monologue counterparts only (a story's parts list), so it
     * is absent on every other row and the card shows no description line.
     */
    description?: string | null;
    thumbnail?: string | null;
    /**
     * The primary asset's type (`video` / `audio` / `image` / …) when the
     * thumbnail came from the counterpart's primary asset — what lets a
     * relationship card render TYPED art. `null` for a curated binding
     * thumbnail or no art at all.
     */
    thumbnailAssetType?: string | null;
    /** The primary asset behind typed art (the playback-resolve target). */
    thumbnailAssetId?: string | null;
    /**
     * The counterpart's OWN asset -> entity edge, when its art came through one.
     *
     * What lets the row's card show the frame at the moment that counterpart appears
     * rather than the top of the programme. Distinct from this row's `metadata`, which
     * says where the counterpart sits inside the PAGE entity's asset — a different claim,
     * and the wrong cue for a card that stands for the counterpart.
     */
    primaryAssetEdge?: {
      relationshipId?: string;
      relationshipType?: string;
      startTime?: number | string | null;
      endTime?: number | string | null;
      guestStartTime?: number | string | null;
      parts?: Array<{
        startTime?: number | string | null;
        endTime?: number | string | null;
      }> | null;
    } | null;
    entityTypeId: string | null;
    tombstone: boolean;
    /**
     * `live` or `final`, and the force-close reason, for an interview counterpart analysed
     * from a live source. Read by the section route from the counterpart's own
     * row, because the relationship projection's display snapshot does not carry them.
     * Absent on every other counterpart.
     */
    analysisStatus?: string | null;
    closedReason?: string | null;
    /**
     * The counterpart's own fields a relationship table asked for as columns
     * (`targetFields` on the read), holding only the names that have a value. Read by the
     * section route from the counterpart's own row. Absent when none were asked for or
     * none has a value.
     */
    fields?: Record<string, string | number | boolean> | null;
    /** `trashed` when the counterpart is in Trash (still readable), `gone` when purged. */
    status?: LinkedEntityStatus | string | null;
    /**
     * The counterpart's projected point, when its type
     * declares a geo display role and the stored value is a valid WGS-84 point. Resolved
     * BY TYPE on the server — never by the field name `coordinates` — and re-checked at
     * the route, so a value here is plottable as-is. `null` / absent = nothing to plot,
     * which is the normal case for every non-place counterpart.
     *
     * `mapView` (an extent) is in the design and not on the wire today; it is typed so a
     * later route can add it without a client change, and read defensively.
     */
    geo?: { lat: number; lon: number; mapView?: number[] | null } | null;
  };
  metadata: Record<string, unknown>;
  createdAt?: string | null;
  /**
   * Who created the link — the relationship table's trailing provenance column.
   *
   * On the wire because the read-plane projection already carried
   * `created_by` (`build_relationship_doc`, a mapped `keyword` on
   * `entities-relationships-*`, so it rides `_source` on every section read); the
   * route simply did not shape it onto the row at first.
   *
   * What does NOT reach a relationship row, and is therefore not faked anywhere:
   * `modelId`, `confidence` and any run id. Those live on a metadata VERSION, not
   * on an edge — so a relationship row's provenance is an actor and a date, and
   * `metadataSectionModel.provenanceOf` (which needs five fields none of which
   * arrive here) is deliberately not reused.
   */
  createdBy?: string | null;
  /**
   * WHO `createdBy` is. `createdBy` is a bare actor id (a pipeline's or a user's, with
   * nothing to say which), so on its own it could only be printed raw. This says the
   * actor's type and, for a pipeline or an agent, its name when the link was written,
   * plus the pipeline run to open.
   *
   * `null` when the read plane cannot say: the document was projected before it carried
   * the block, or the link was written before provenance stamping.
   */
  linkedBy?: RelationshipLinkedBy | null;
  /**
   * The intermediate of a two-hop row (`relationshipProfile.via`): the first hop's
   * counterpart this row was reached THROUGH — the production scene a narrative scene's
   * "Shot at" location is used by. Absent on a one-hop section.
   */
  via?: {
    entityId: string;
    title?: string | null;
    entityTypeId?: string | null;
  } | null;
}

/** One asset-section row. `display.tombstone` rows still render. */
export interface AssetSectionRow {
  relationshipId: string;
  assetId: string;
  relationshipType: string;
  display: {
    title: string | null;
    thumbnail?: string | null;
    assetType: string | null;
    tombstone: boolean;
  };
  predicates: Record<string, unknown>;
  metadata: Record<string, unknown>;
  createdAt?: string | null;
}

/** A section page: rows + cursor pagination + the whole-section total. */
export interface SectionPage<TRow> {
  items: TRow[];
  pagination: { nextCursor: string | null; hasMore: boolean; pageSize: number };
  /** `meta.summary.total` — the section query's own `hits.total` (count = list). */
  total: number;
}

/** The `meta.summary` half of the section envelope. */
interface SectionSummaryMeta {
  meta?: { summary?: { total?: number } };
}

/** Resolution query key. `version` is non-null only for the one-shot reconcile. */
export const resolvedViewKey = (entityTypeId: string, version: number | null = null) =>
  ['entity-views', 'resolve', entityTypeId, version] as const;

/** Context-summary query key. */
export const contextSummaryKey = (entityId: string) =>
  ['entities', entityId, 'context-summary'] as const;

/** Section query key — `params` keeps each filter/page combination distinct. */
export const sectionKey = <TParams extends object>(
  entityId: string,
  kind: 'relationships' | 'assets',
  params: TParams
) => ['entities', entityId, 'sections', kind, params] as const;

function appendSectionPagingParams(search: URLSearchParams, params: SectionPagingParams): void {
  if (params.pageSize != null) search.set('pageSize', String(params.pageSize));
  if (params.cursor) search.set('cursor', params.cursor);
  if (params.sort) search.set('sort', params.sort);
  if (params.order) search.set('order', params.order);
}

function unwrapSectionPage<TRow>(
  response: ApiListResponse<TRow> & SectionSummaryMeta
): SectionPage<TRow> {
  return {
    items: response.data.items,
    pagination: response.data.pagination,
    total: response.meta?.summary?.total ?? response.data.items.length,
  };
}

function isParamRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

/**
 * Whether two section query keys differ in **`pageSize` alone**.
 *
 * The scope test behind {@link keepSectionPageDuringResize}. A section key is
 * `['entities', id, 'sections', kind, params]`, and `params` carries far more than
 * the page size — `relationshipType`, `direction`, `sort`, `order`, `assetType`. A
 * blanket `keepPreviousData` would therefore paint one entity's rows (or one
 * DIRECTION's rows) under another's heading for the length of a refetch, which is
 * stale data shown under the wrong label. Only a page-size change is a
 * "different view of the same rows".
 */
function isPageSizeOnlyKeyChange(previousKey: unknown, nextKey: readonly unknown[]): boolean {
  if (!Array.isArray(previousKey) || previousKey.length !== nextKey.length) return false;
  for (let index = 0; index < nextKey.length - 1; index += 1) {
    if (previousKey[index] !== nextKey[index]) return false;
  }
  const previousParams = previousKey[previousKey.length - 1];
  const nextParams = nextKey[nextKey.length - 1];
  if (!isParamRecord(previousParams) || !isParamRecord(nextParams)) return false;
  let sawPageSizeChange = false;
  for (const key of new Set([...Object.keys(previousParams), ...Object.keys(nextParams)])) {
    // IDENTITY, not structure. Every param this helper sees today is either a scalar or
    // an object a CALLER holds stable across the resize — the asset section's
    // `predicates` is the active chip object living in React state, so the expand's key
    // carries the very same reference. A caller that rebuilds an object-valued param on
    // every render would lose the placeholder here, silently; recorded as a residual
    // rather than guarded, because nothing in the tree does that and an unprovable
    // change to a shared helper is worse than the note.
    if (previousParams[key] === nextParams[key]) continue;
    if (key !== 'pageSize') return false;
    sawPageSizeChange = true;
  }
  return sawPageSizeChange;
}

/**
 * `placeholderData` that survives "View all ›" and nothing else.
 *
 * Expanding a section changes `pageSize`, which changes the query key — a NEW query
 * with no data of its own. Without a placeholder the rows go to `[]`, `total` to
 * `0`, and the footer the reader just clicked DISAPPEARS with no skeleton and no
 * spinner: the affordance deletes itself on use. `useResolvedView`'s
 * `placeholderData: keepPreviousData` is the in-repo shape of the fix, but a
 * blanket version is wrong here for the reason in
 * {@link isPageSizeOnlyKeyChange} — so this is the function form, scoped.
 */
function keepSectionPageDuringResize<TRow>(
  currentKey: readonly unknown[]
): (
  previous: SectionPage<TRow> | undefined,
  previousQuery: { queryKey: readonly unknown[] } | undefined
) => SectionPage<TRow> | undefined {
  return (previous, previousQuery) =>
    previous !== undefined && isPageSizeOnlyKeyChange(previousQuery?.queryKey, currentKey)
      ? previous
      : undefined;
}

/**
 * `GET entity-views/resolve?entityType={id}` — the resolved view definition behind an
 * entity page. Response is enveloped (`{data, meta}`), like every sibling here.
 *
 * `retry: false` because resolution never 404s on absence — the fallback rung is a 200 with
 * a null body — so any error is a real failure to degrade on.
 *
 * `placeholderData: keepPreviousData` because arming the reconciliation changes the query
 * key, and a new query has no data of its own; without it the renderer would drop to
 * `isPending` and replace correct sections with the neutral shell.
 *
 * @param entityTypeId - Entity type slug. Empty disables the query.
 * @param options.version - The context summary's echoed version when the two disagreed. It
 *   is in the query key AND on the URL: the endpoint is version-less by design and ignores
 *   unknown params, so without a different URL the reconciliation could be answered from
 *   the same browser-cache entry that produced the mismatch.
 */
export function useResolvedView(entityTypeId: string, options?: { version?: number | null }) {
  const version = options?.version ?? null;
  return useQuery<ResolvedView>({
    queryKey: resolvedViewKey(entityTypeId, version),
    enabled: entityTypeId !== '',
    queryFn: async () => {
      const params = new URLSearchParams({ entityType: entityTypeId });
      if (version !== null) params.set('version', String(version));
      const response = await api.get<ApiResponse<ResolvedView>>(
        `entity-views/resolve?${params.toString()}`
      );
      return response.data;
    },
    retry: false,
    // Keyed by entity TYPE, so one fetch serves every entity of that type and it changes
    // only when a view is published. A mid-session publish is still caught: the context
    // summary echoes the active {scope, version} and the renderer refetches once when they
    // disagree.
    staleTime: 5 * 60 * 1000,
    gcTime: 30 * 60 * 1000,
    // Keeps the rendered definition through the reconcile refetch.
    placeholderData: keepPreviousData,
  });
}

/**
 * Eagerly warm the resolved-view cache for a set of entity types.
 *
 * The resolved definition is keyed by entity TYPE, so prefetching one entry per
 * type on the entities LIST makes the first click into any entity render from
 * cache — no neutral "Loading" shell. Pair with the `staleTime` on
 * {@link useResolvedView}: prefetch primes the entry, the staleTime keeps every
 * later open a cache hit.
 *
 * Implementation notes:
 * - `prefetchQuery` no-ops when a fresh entry already exists, so this is cheap to
 *   call on every render of the list — it fires at most one request per type per
 *   `staleTime` window, never a request storm.
 * - Uses the SAME queryKey/queryFn/config as `useResolvedView` (version `null`),
 *   so the primed entry is the exact one the renderer reads.
 * - Errors are swallowed by `prefetchQuery`: a failed prefetch never surfaces on
 *   the list; the renderer degrades to the fallback on its own read if
 *   resolution truly fails.
 * - **Deferred to idle, and that is the point of the wrapper.** Idempotent is not the
 *   same as free: on a cold list open this fires one request per catalog type, all at
 *   once, at exactly the moment the entity page, the type catalog, the favorites and
 *   every card thumbnail are also in flight — speculation about a click that may never
 *   happen, competing with the paint the user is waiting for. `requestIdleCallback`
 *   moves it behind that work without giving up the warm cache; the `timeout` keeps it
 *   from being starved indefinitely on a busy tab, and the cancel on unmount keeps a
 *   navigation away from the list from paying for it at all.
 */
export function usePrefetchResolvedViews(entityTypeIds: string[]) {
  const queryClient = useQueryClient();
  // Stable primitive dependency so the effect only re-runs when the set changes.
  const key = [...new Set(entityTypeIds.filter(Boolean))].sort().join(',');
  useEffect(() => {
    if (key === '') return;
    const prefetch = () => {
      for (const entityTypeId of key.split(',')) {
        void queryClient.prefetchQuery(resolvedViewQueryOptions(entityTypeId));
      }
    };
    // Safari has no requestIdleCallback; a macrotask is the honest fallback — it still
    // yields to the paint, which is the property that matters here.
    const idle = window.requestIdleCallback;
    if (typeof idle === 'function') {
      const handle = idle(prefetch, { timeout: 3000 });
      return () => window.cancelIdleCallback?.(handle);
    }
    const timer = setTimeout(prefetch, 1000);
    return () => clearTimeout(timer);
  }, [key, queryClient]);
}

/**
 * The query options `useResolvedView` and its prefetch share.
 *
 * Factored out because two call sites reading the same document through two hand-copied
 * fetchers is how one of them quietly drifts onto a different key and stops being the entry
 * the renderer reads.
 */
function resolvedViewQueryOptions(entityTypeId: string) {
  return {
    queryKey: resolvedViewKey(entityTypeId, null),
    queryFn: async () => {
      const params = new URLSearchParams({ entityType: entityTypeId });
      const response = await api.get<ApiResponse<ResolvedView>>(
        `entity-views/resolve?${params.toString()}`
      );
      return response.data;
    },
    staleTime: 5 * 60 * 1000,
    gcTime: 30 * 60 * 1000,
    retry: false,
  };
}

/**
 * Total screen time across every asset, in milliseconds.
 *
 * Derived from the per-asset rows rather than read from the tenant aggregate, because the
 * two answer different questions: the tenant row is the fold of the whole ledger
 * including runs whose assets have since been deleted, and a panel listing assets should
 * total the rows it is actually showing. Where they differ, the difference is real.
 */
export function totalScreenTimeMs(rollups: IdentityRollups | undefined): number {
  if (!rollups) return 0;
  return rollups.assets.reduce((sum, row) => sum + (row.totalScreenTimeMs || 0), 0);
}

/**
 * `GET entities/{id}/context-summary` — the page-open aggregation.
 *
 * `Cache-Control: private` and **no ETag by design**: the counts are
 * caller-permission scoped and the action booleans are per-principal, so the
 * response is never shareable and is evaluated fresh per navigation. A short
 * `staleTime` keeps a same-session re-open cheap without pretending the payload
 * is cacheable across principals.
 */
export function useContextSummary(entityId: string) {
  // The relationship counts come back capped at what this session's unlinks left, until a
  // refetch returns a summary that already excludes the rows (see `recentlyRemoved.ts`).
  // Applied here, once, so every number the page reads off the summary agrees: the band,
  // the jump bar chip and the card. A new ceilings map is a new `select`, so it re-runs.
  const linkCeilings = useLinkCeilings();
  const select = useCallback(
    (data: ContextSummary) => capSummaryLinkCounts(data, linkCeilings),
    [linkCeilings]
  );
  return useQuery<ContextSummary>({
    queryKey: contextSummaryKey(entityId),
    select,
    enabled: entityId !== '',
    queryFn: async () => {
      const response = await api.get<ApiResponse<ContextSummary>>(
        `entities/${entityId}/context-summary`
      );
      return response.data;
    },
    retry: false,
    staleTime: 30 * 1000,
  });
}

/**
 * One page of a relationship section.
 * `relationshipType` + `direction` are REQUIRED by the endpoint (a 400 otherwise).
 *
 * `options.enabled` holds the read for a caller that has not decided its `direction`
 * yet; `placeholderData` keeps the current page on screen across a `pageSize`-only
 * key change, which is what "View all ›" is. See both helpers above.
 */
export function useSectionRelationships(
  entityId: string,
  params: RelationshipSectionParams,
  options?: SectionQueryOptions
) {
  const queryKey = sectionKey(entityId, 'relationships', params);
  return useQuery<SectionPage<RelationshipSectionRow>>({
    queryKey,
    enabled: (options?.enabled ?? true) && entityId !== '' && params.relationshipType !== '',
    placeholderData: keepSectionPageDuringResize<RelationshipSectionRow>(queryKey),
    queryFn: async ({ signal }) => {
      const search = new URLSearchParams({
        relationshipType: params.relationshipType,
        direction: params.direction,
      });
      if (params.counterpartTypes && params.counterpartTypes.length > 0) {
        search.set('counterpartTypes', params.counterpartTypes.join(','));
      }
      if (params.via?.relationshipType) {
        search.set('viaRelationshipType', params.via.relationshipType);
        search.set('viaDirection', params.via.direction);
      }
      if (params.targetFields && params.targetFields.length > 0) {
        search.set('targetFields', params.targetFields.join(','));
      }
      appendSectionPagingParams(search, params);
      return unwrapSectionPage(
        await api.get<ApiListResponse<RelationshipSectionRow> & SectionSummaryMeta>(
          `entities/${entityId}/sections/relationships?${search.toString()}`,
          { signal: composeSectionSignal(signal, options?.timeoutMs) }
        )
      );
    },
    retry: false,
    staleTime: 30 * 1000,
  });
}

/**
 * One page of an asset section. All filters are optional.
 *
 * At parity with {@link useSectionRelationships} since the change that gave this hook
 * its first production caller:
 *
 * - `placeholderData` keeps the current page on screen across a `pageSize`-only key
 *   change — which is what "View all ›" is. Without it the rows went to `[]`, `total`
 *   to `0`, and the footer the reader had just clicked vanished with no skeleton: the
 *   affordance deleted itself on use. The scoping
 *   matters as much as the placeholder: a CHIP change is a different `assetType` /
 *   `predicates`, therefore different rows, and painting the previous chip's rows under
 *   a new chip shows stale data under the wrong label — `isPageSizeOnlyKeyChange` keeps the old page only
 *   when the key differs in `pageSize` alone.
 * - `options.enabled` is ANDed with the hook's own gate, so a caller can hold the read
 *   without changing its key.
 */
export function useSectionAssets(
  entityId: string,
  params: AssetSectionParams = {},
  options?: SectionQueryOptions
) {
  const queryKey = sectionKey(entityId, 'assets', params);
  return useQuery<SectionPage<AssetSectionRow>>({
    queryKey,
    enabled: (options?.enabled ?? true) && entityId !== '',
    placeholderData: keepSectionPageDuringResize<AssetSectionRow>(queryKey),
    queryFn: async ({ signal }) => {
      const search = new URLSearchParams();
      if (params.assetType) search.set('assetType', params.assetType);
      if (params.predicates) search.set('predicates', JSON.stringify(params.predicates));
      if (params.search?.trim()) search.set('search', params.search.trim());
      appendSectionPagingParams(search, params);
      const qs = search.toString();
      return unwrapSectionPage(
        await api.get<ApiListResponse<AssetSectionRow> & SectionSummaryMeta>(
          qs
            ? `entities/${entityId}/sections/assets?${qs}`
            : `entities/${entityId}/sections/assets`,
          { signal: composeSectionSignal(signal, options?.timeoutMs) }
        )
      );
    },
    retry: false,
    staleTime: 30 * 1000,
  });
}
