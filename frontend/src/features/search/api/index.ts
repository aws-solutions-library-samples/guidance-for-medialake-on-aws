/**
 * Search Feature - API Hooks
 *
 * ONE resource: ``POST /search``, over the unified ``content-search`` projection. It
 * returns assets and timeline moments interleaved in one ranked list, and their BM25
 * scores are comparable *by construction* — one index, one population, one IDF — so
 * there is no fusion step and no client-side merge of two lists.
 *
 * ``POST /search/query``, ``POST /search/segments`` and the legacy ``GET /search`` are
 * GONE from the backend, not deprecated. There is deliberately **no fallback**: with no
 * published profile the route answers ``503 PROFILE_UNAVAILABLE``, which is a setup
 * state to surface, and the old fallback now points at a route that 404s. Guessing a
 * default field is exactly the unvalidated behaviour the binding model removes.
 *
 * Filters travel as a structured object keyed by logical ``fieldId`` rather than
 * ``facet.{field}`` query params: the query builder resolves each id through the
 * projection's activated bindings, so the server needs the field ids, not a flattened
 * string.
 */

import { useInfiniteQuery, useQuery, useQueryClient } from '@tanstack/react-query';
import { api, ApiError } from '@/shared/api';
import type {
  SearchCapabilities,
  SearchFacets,
  SearchFilters,
  SearchResponse,
  SearchSort,
  SelectableSearchProfile,
} from '../types';
import { DEFAULT_PAGE_SIZE } from '../constants';
import { readCapabilitiesSnapshot, writeCapabilitiesSnapshot } from './capabilitiesSnapshot';

/**
 * The wire facet shape: ``{ control, label, buckets: [{value, count, documentCount}] }``
 * for a multiselect, ``{ control: 'range', label, min, max }`` for a range.
 *
 * The facet panel reads ``values`` and ``range``, so normalize here rather than
 * teaching the component the wire shape — the two differ, and a component that reads
 * both would make it impossible to tell which one the server actually sent.
 */
interface RawFacet {
  control: 'multiselect' | 'range';
  label?: string | null;
  fieldType?: string;
  buckets?: { value: string; count: number; documentCount?: number }[];
  values?: { value: string; count: number; documentCount?: number }[];
  min?: number | null;
  max?: number | null;
  range?: { min: number | null; max: number | null };
}

function normalizeFacets(data: SearchResponse): SearchResponse {
  if (!data.facets) return data;
  const facets: SearchFacets = {};
  for (const [field, raw] of Object.entries(data.facets as Record<string, RawFacet>)) {
    facets[field] =
      raw.control === 'range'
        ? {
            control: 'range',
            label: raw.label,
            fieldType: raw.fieldType,
            range: raw.range ?? { min: raw.min ?? null, max: raw.max ?? null },
          }
        : {
            control: 'multiselect',
            label: raw.label,
            fieldType: raw.fieldType,
            values: raw.values ?? raw.buckets ?? [],
          };
  }
  return { ...data, facets };
}

/** Query key factory for search. */
export const searchKeys = {
  all: ['search'] as const,
  results: () => [...searchKeys.all, 'results'] as const,
  result: (filters: SearchFilters, sort: SearchSort, pageSize: number) =>
    [...searchKeys.results(), { filters, sort, pageSize }] as const,
  capabilities: (profileId?: string) =>
    [...searchKeys.all, 'capabilities', profileId ?? null] as const,
  profiles: () => [...searchKeys.all, 'profiles'] as const,
};

/** Raw backend envelope ({ data, meta }). */
interface Envelope<T> {
  data: T;
}

/** Request body for ``POST /search``. */
export interface ContentSearchBody {
  q?: string;
  profileId?: string;
  /**
   * The profile revision this request was shaped for, from capabilities. The route answers
   * `409 PROFILE_REVISION_CHANGED` if the profile has since been republished, so a request
   * built from revision N's facets and scope is never executed under revision N+1.
   */
  profileRevision?: number;
  sort?: string;
  order?: string;
  pageSize: number;
  /** Opaque cursor, exactly as returned in `pagination.nextCursor`. */
  cursor?: string;
  /**
   * Defeat moment merging for this request.
   *
   * Defeat-only by design : a request may switch merging OFF, which is what
   * makes the merge falsifiable — re-running with `false` must return exactly
   * `contributors - moments` more rows. It may NOT switch merging on,
   * because a profile with merging disabled never had its span validated at publish.
   */
  mergeMoments?: boolean;
  /** Semantic retrieval requested by the caller. Omitted when off. */
  semantic?: boolean;
  /**
   * Document kinds to return (`asset`, `segment`, `entity`). NARROWING only: the server
   * intersects it with what the profile searches and refuses a type it does not. Omitted
   * means every kind the profile targets — the blended search page's behaviour.
   */
  types?: string[];
  /**
   * Document fields each item should carry (camelCase, dotted paths allowed, e.g.
   * `metadata.technical.video`). Identity fields (`assetId`, `docId`, `documentKind`, …)
   * always come back. Omitted means whole documents.
   */
  fields?: string[];
  filters?: {
    values?: Record<string, string[]>;
    ranges?: Record<string, { gte?: string; lte?: string }>;
    /** `exists` | `missing` per field id — see `SearchFilters.facetPresence`. */
    presence?: Record<string, string>;
    /** The entity selection — see `SearchFilters.entities`. */
    entities?: { ids?: string[]; typeIds?: string[] };
  };
}

/** The kinds each rail searches. Scope, sent as the request's `types`. */
export const RAIL_TYPES = {
  assets: ['asset', 'segment'],
  entities: ['entity'],
} as const;

/** Sorted, de-duplicated, or `undefined` when empty — an empty list must never be sent. */
export function canonicalTypes(types: readonly string[] | undefined): string[] | undefined {
  if (!types?.length) return undefined;
  return [...new Set(types)].sort();
}

/**
 * Serialise store filters/sort/pageSize/cursor into the ``POST /search`` body.
 *
 * Exported for tests: this is the whole request contract, and an omitted key here is
 * indistinguishable from a server that ignored it.
 */
export function buildContentSearchBody(
  filters: SearchFilters,
  sort: SearchSort,
  pageSize: number,
  options: {
    cursor?: string;
    profileId?: string;
    profileRevision?: number;
    mergeMoments?: boolean;
    types?: readonly string[];
    fields?: readonly string[];
  } = {}
): ContentSearchBody {
  const values: Record<string, string[]> = {};
  for (const [fieldId, selected] of Object.entries(filters.facetValues ?? {})) {
    if (selected?.length) values[fieldId] = selected;
  }
  // Scope travels as `types`, from the filters (the request's own scope) or an explicit
  // option. Sorted and de-duplicated so one scope is one body and therefore one cache key.
  const types = canonicalTypes(options.types ?? filters.types);
  const ranges: Record<string, { gte?: string; lte?: string }> = {};
  for (const [fieldId, range] of Object.entries(filters.facetRanges ?? {})) {
    if (range.min || range.max) {
      ranges[fieldId] = {
        ...(range.min ? { gte: range.min } : {}),
        ...(range.max ? { lte: range.max } : {}),
      };
    }
  }
  // Presence is passed through as-is: the two modes are a closed vocabulary the server
  // validates, and silently dropping an unknown one here would hide a client bug behind an
  // unfiltered search that returns a plausible full page.
  const presence: Record<string, string> = {};
  for (const [fieldId, mode] of Object.entries(filters.facetPresence ?? {})) {
    if (mode) presence[fieldId] = mode;
  }
  // The entity selection, canonical (sorted, de-duplicated) so one selection is one body.
  const entityIds = canonicalTypes(filters.entities?.ids);
  const entityTypeIds = canonicalTypes(filters.entities?.typeIds);
  const entities =
    entityIds || entityTypeIds
      ? {
          ...(entityIds ? { ids: entityIds } : {}),
          ...(entityTypeIds ? { typeIds: entityTypeIds } : {}),
        }
      : undefined;
  const query = filters.query?.trim();
  return {
    ...(query ? { q: query } : {}),
    ...(options.profileId ? { profileId: options.profileId } : {}),
    ...(typeof options.profileRevision === 'number'
      ? { profileRevision: options.profileRevision }
      : {}),
    sort: sort.field,
    order: sort.order,
    pageSize,
    ...(options.cursor ? { cursor: options.cursor } : {}),
    // Sent only to DEFEAT merging. Omitted otherwise, so the profile's own policy
    // decides — sending `true` would read as the client enabling it, which the route
    // refuses anyway.
    ...(options.mergeMoments === false ? { mergeMoments: false } : {}),
    // Sent only when ON. An explicit `false` would be indistinguishable from the
    // default and would add a key to every body for no behaviour.
    ...(filters.semantic ? { semantic: true } : {}),
    // Sent only when non-empty: an empty list would read as "return nothing" rather than
    // "no narrowing", and the server treats the two very differently.
    ...(types ? { types } : {}),
    ...(options.fields?.length ? { fields: [...options.fields] } : {}),
    ...(Object.keys(values).length ||
    Object.keys(ranges).length ||
    Object.keys(presence).length ||
    entities ||
    filters.collectionId
      ? {
          filters: {
            values,
            ranges,
            presence,
            ...(entities ? { entities } : {}),
            ...(filters.collectionId ? { collectionId: filters.collectionId } : {}),
          },
        }
      : {}),
  };
}

/**
 * Infinite (cursor-paginated) blended content search.
 *
 * Returns assets AND timeline moments in one ranked page; read each item's
 * ``documentKind`` to render it. What is searchable, which kinds come back, and whether
 * overlapping segments merge into one moment are all decided by the resolved PROFILE,
 * not by this hook.
 *
 * @example
 * const { data, fetchNextPage, hasNextPage } = useContentSearch({ query: 'sunset' }, { field: 'relevance', order: 'desc' });
 * const items = data?.pages.flatMap((p) => p.items) ?? [];
 */
export function useContentSearch(
  filters: SearchFilters,
  sort: SearchSort,
  pageSize: number = DEFAULT_PAGE_SIZE,
  options?: {
    enabled?: boolean;
    profileId?: string;
    /** From capabilities; see `ContentSearchBody.profileRevision`. */
    profileRevision?: number;
    mergeMoments?: boolean;
  }
) {
  const queryClient = useQueryClient();
  return useInfiniteQuery({
    queryKey: [
      ...searchKeys.result(filters, sort, pageSize),
      options?.profileId ?? null,
      options?.profileRevision ?? null,
      options?.mergeMoments ?? null,
    ],
    // `signal` is react-query's, and threading it is not cosmetic: `POST /search` is the
    // most expensive read in the product — msearch fan-out across projections, RRF fusion, a
    // diversity pass, a result-set cache write and optionally a cross-encoder rerank. An
    // abandoned search (the user kept typing, changed a facet, left the page) otherwise runs to
    // completion server-side and pays all of that for a page nobody will read.
    queryFn: async ({ pageParam, signal }) => {
      const post = async (profileRevision: number | undefined) => {
        const body = buildContentSearchBody(filters, sort, pageSize, {
          cursor: pageParam as string | undefined,
          profileId: options?.profileId,
          profileRevision,
          mergeMoments: options?.mergeMoments,
        });
        const response = await api.post<Envelope<SearchResponse>>('search', body, { signal });
        return normalizeFacets(response.data);
      };
      try {
        return await post(options?.profileRevision);
      } catch (error) {
        if (!isProfileRevisionChanged(error)) throw error;
        // The profile was republished after capabilities were read. Refresh them — the cache
        // AND the persisted snapshot — and retry ONCE with the current revision. A second
        // conflict propagates: something is republishing in a loop, and retrying would hide it.
        const fresh = await queryClient.fetchQuery({
          queryKey: searchKeys.capabilities(options?.profileId),
          queryFn: ({ signal: s }) => fetchSearchCapabilities(options?.profileId, s),
          staleTime: 0,
        });
        return post(fresh.profile?.revision);
      }
    },
    initialPageParam: undefined as string | undefined,
    getNextPageParam: (lastPage) =>
      lastPage.pagination.hasMore ? (lastPage.pagination.nextCursor ?? undefined) : undefined,
    staleTime: 30 * 1000, // 30 seconds
    enabled: options?.enabled ?? true,
  });
}

/**
 * What the resolved profile can do — sorts, facets, and the KINDS it targets.
 *
 * Fetched separately from the results because the result list needs ``targets`` before
 * the first response: deriving "does this search return moments" from page 1 would flip
 * the layout as the user types, and would render an asset-only page of a
 * moment-searching profile with the wrong list.
 *
 * A 503 here means no profile is published. It is surfaced as an error rather than
 * retried: the fix is an administrator publishing a profile, not another request.
 */
/** Fetch capabilities for a profile choice, writing the persisted snapshot. */
async function fetchSearchCapabilities(
  profileId: string | undefined,
  signal?: AbortSignal
): Promise<SearchCapabilities> {
  const path = profileId
    ? `search/capabilities?profileId=${encodeURIComponent(profileId)}`
    : 'search/capabilities';
  const response = await api.get<Envelope<SearchCapabilities>>(path, { signal });
  writeCapabilitiesSnapshot(profileId, response.data);
  return response.data;
}

/** The route's answer when a request was shaped for an older revision of the profile. */
export function isProfileRevisionChanged(error: unknown): boolean {
  return ApiError.isApiError(error) && String(error.code) === 'PROFILE_REVISION_CHANGED';
}

export function useSearchCapabilities(options?: { profileId?: string; enabled?: boolean }) {
  const profileId = options?.profileId;
  return useQuery({
    queryKey: searchKeys.capabilities(profileId),
    queryFn: ({ signal }) => fetchSearchCapabilities(profileId, signal),
    // The previous session's answer seeds the query so the search page's first
    // request is not held for one capabilities round trip; dated by its write time,
    // so a snapshot older than staleTime still refetches in the background.
    initialData: () => readCapabilitiesSnapshot(profileId)?.data,
    initialDataUpdatedAt: () => readCapabilitiesSnapshot(profileId)?.updatedAt,
    // The profile changes when an administrator publishes one, not between keystrokes.
    staleTime: 5 * 60 * 1000,
    retry: false,
    enabled: options?.enabled ?? true,
  });
}

/** Paginated backend envelope ({ data: { items, pagination }, meta }). */
interface ListEnvelope<T> {
  data: { items: T[] };
}

/**
 * The profiles this caller may select, from ``GET /search/profiles``.
 *
 * Distinct from Config's admin list at ``/config/settings/search/profiles``: that one
 * is the authoring surface and shows every profile regardless of who can use it. This
 * one is permission-filtered, and an unauthorized profile is ABSENT rather than
 * returned-and-disabled — a disabled entry still discloses that it exists .
 * So render every item and never filter again here.
 *
 * Not `retry: false` like capabilities: a failure here costs the selector, not the
 * search. The page keeps working on the tenant default.
 */
export function useSelectableSearchProfiles(options?: { enabled?: boolean }) {
  return useQuery({
    queryKey: searchKeys.profiles(),
    queryFn: async ({ signal }) => {
      const response = await api.get<ListEnvelope<SelectableSearchProfile>>('search/profiles', {
        signal,
      });
      return response.data.items;
    },
    // Profiles change when an administrator publishes one, not between keystrokes.
    staleTime: 5 * 60 * 1000,
    enabled: options?.enabled ?? true,
  });
}
