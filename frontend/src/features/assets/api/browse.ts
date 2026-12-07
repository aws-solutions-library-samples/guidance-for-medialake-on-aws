/**
 * Assets browse — the assets page's data source, served by OpenSearch.
 *
 * The page used to read `GET /assets`, a DynamoDB scan in no particular order, and sort
 * whatever had loaded so far in the browser. "Newest first" was therefore never true
 * across the library: each page was an arbitrary slice. This hook asks `POST /search`
 * instead, which sorts in the index and pages with a cursor, so the order is global.
 *
 * Three server-side parameters do the work:
 *
 * - `types: ['asset']` — the default profile also searches timeline moments; an
 *   empty-query, date-sorted page would otherwise be crowded with segments.
 * - `sort` / `order` — mapped from the card sort menu (see {@link resolveServerSort}).
 * - `fields` — what the Fields menu has switched on, so the server returns only what a
 *   card will render (see {@link serverFieldsFor}).
 *
 * Anything else the server accepts (`q`, `filters`, `profileId`) is forwarded verbatim
 * through `params`, so a caller can narrow the browse without this module learning about
 * each control.
 *
 * Keyed under `searchKeys.all` so the live-status websocket invalidation, which already
 * refreshes search results, refreshes this page too.
 */

import { keepPreviousData, useInfiniteQuery } from '@tanstack/react-query';
import { api, ApiError } from '@/shared/api';
import { buildContentSearchBody, searchKeys, type ContentSearchBody } from '@/features/search/api';
import type { SearchCapabilities, SearchResponse } from '@/features/search/types';
import type { MetadataFieldId } from '@/shared/components/cards/fields/registry';
import type { SortDirection, SortField } from '@/stores/cardPreferencesStore';

/** The document type the assets page browses. */
export const ASSET_BROWSE_TYPES = ['asset'] as const;

/** Default order of the assets page: newest created first. */
export const ASSET_BROWSE_DEFAULT_SORT: { field: AssetBrowseSortField; order: SortDirection } = {
  field: 'dateCreated',
  order: 'desc',
};

/** Card sort fields the assets page can have the SERVER order by. */
export type AssetBrowseSortField = Extract<SortField, 'dateCreated' | 'dateModified' | 'name'>;

export const ASSET_BROWSE_SORT_FIELDS: readonly AssetBrowseSortField[] = [
  'dateCreated',
  'dateModified',
  'name',
];

/**
 * Fields every browse card needs whatever the Fields menu shows: the card's title, icon,
 * status chip (``effectiveStorageStatus`` drives its Uploading state), thumbnail and inline
 * player, plus the two dates the sort menu orders by.
 */
export const ASSET_BROWSE_BASE_FIELDS: readonly string[] = [
  'title',
  'assetType',
  'status',
  'effectiveStorageStatus',
  'thumbnailPath',
  'proxyPath',
  'createdAt',
  'updatedAt',
];

/**
 * Which document fields each Fields-menu entry is rendered from.
 *
 * An empty list means the asset search document does not carry it (`description` is not
 * projected), so selecting it fetches nothing extra and the card omits the row, exactly
 * as it does for any empty field.
 */
export const CARD_FIELD_TO_SERVER_FIELDS: Record<MetadataFieldId, readonly string[]> = {
  filename: ['title'],
  fileType: ['assetType'],
  // `representations` is the fallback when the media-info metadata is absent: every
  // registered representation records its own size and technical facts.
  fileSize: ['metadata.technical.general', 'representations'],
  dimensions: ['metadata.technical.video', 'representations'],
  duration: ['metadata.technical.general', 'representations'],
  dateCreated: ['createdAt'],
  dateModified: ['updatedAt'],
  tags: ['tags'],
  description: [],
  owner: ['createdBy'],
};

/**
 * The `fields` to request for the Fields menu's current selection.
 *
 * Sorted and de-duplicated, so reordering fields in the menu (which changes nothing the
 * server returns) does not change the query key and refetch.
 */
export function serverFieldsFor(visible: readonly MetadataFieldId[]): string[] {
  const fields = new Set<string>(ASSET_BROWSE_BASE_FIELDS);
  for (const id of visible) {
    for (const field of CARD_FIELD_TO_SERVER_FIELDS[id] ?? []) fields.add(field);
  }
  return [...fields].sort();
}

/**
 * The profile's title sort, if it offers one.
 *
 * Title ordering is a BOUND sort, not an intrinsic one, so its id is minted per profile
 * (`fld-system-asset-base-title` in the seeded profile). Matched by the `-title` suffix
 * of the profile's own advertised sorts rather than hard-coded, so a tenant profile that
 * exposes a title sort under its own id still works, and one that exposes none simply
 * does not offer "Name".
 */
export function titleSortFieldId(capabilities: SearchCapabilities | undefined): string | null {
  const match = (capabilities?.sorts ?? []).find((s) => /(^|[-.])title$/i.test(s.fieldId));
  return match?.fieldId ?? null;
}

/** The server `sort` for a card sort field, or `null` when the profile cannot serve it. */
export function resolveServerSort(
  field: AssetBrowseSortField,
  capabilities: SearchCapabilities | undefined
): string | null {
  switch (field) {
    case 'dateCreated':
      return 'createdAt';
    case 'dateModified':
      return 'updatedAt';
    case 'name':
      return titleSortFieldId(capabilities);
  }
}

/** Card sort fields the current profile can actually serve, in menu order. */
export function availableBrowseSorts(
  capabilities: SearchCapabilities | undefined
): AssetBrowseSortField[] {
  return ASSET_BROWSE_SORT_FIELDS.filter((f) => resolveServerSort(f, capabilities) !== null);
}

/** Extra server-side parameters forwarded verbatim into the `POST /search` body. */
export type AssetBrowseParams = Pick<ContentSearchBody, 'q' | 'profileId' | 'filters'>;

export interface AssetBrowseRequest {
  /** Server sort key — `createdAt`, `updatedAt` or a profile sort field id. */
  sort: string;
  order: SortDirection;
  /** Server fields to return; see {@link serverFieldsFor}. */
  fields: readonly string[];
  pageSize?: number;
  params?: AssetBrowseParams;
}

export const ASSET_BROWSE_PAGE_SIZE = 48;

/** The exact `POST /search` body for one browse page. Exported for tests. */
export function buildAssetBrowseBody(
  request: AssetBrowseRequest,
  cursor?: string
): ContentSearchBody {
  const { params = {} } = request;
  const base = buildContentSearchBody(
    { query: params.q ?? '' },
    { field: request.sort, order: request.order },
    request.pageSize ?? ASSET_BROWSE_PAGE_SIZE,
    {
      cursor,
      profileId: params.profileId,
      types: ASSET_BROWSE_TYPES,
      fields: request.fields,
    }
  );
  return params.filters ? { ...base, filters: params.filters } : base;
}

export const assetBrowseKeys = {
  all: [...searchKeys.all, 'asset-browse'] as const,
  list: (request: AssetBrowseRequest) => [...assetBrowseKeys.all, request] as const,
};

/**
 * Cursor-paginated asset browse in SERVER order.
 *
 * `placeholderData: keepPreviousData` so switching a field or the sort keeps the current
 * grid on screen until the new page arrives, rather than flashing the skeleton.
 */
export function useAssetBrowse(request: AssetBrowseRequest, options?: { enabled?: boolean }) {
  return useInfiniteQuery({
    queryKey: assetBrowseKeys.list(request),
    queryFn: async ({ pageParam, signal }) => {
      const body = buildAssetBrowseBody(request, pageParam);
      const response = await api.post<{ data: SearchResponse }>('search', body, { signal });
      return response.data;
    },
    initialPageParam: undefined as string | undefined,
    getNextPageParam: (lastPage) =>
      lastPage.pagination.hasMore ? (lastPage.pagination.nextCursor ?? undefined) : undefined,
    placeholderData: keepPreviousData,
    staleTime: 30 * 1000,
    // A setup state or a refused request will not fix itself on a retry; a transient
    // failure gets one more try.
    retry: (failureCount, error) =>
      failureCount < 1 && !isSearchProfileUnavailable(error) && !isClientError(error),
    enabled: options?.enabled ?? true,
  });
}

/**
 * `503 PROFILE_UNAVAILABLE`: no search profile is published. A setup state for an
 * administrator to fix — not a failed query, and not an empty library.
 *
 * Matched on the CODE only. The same route also answers `503 SEARCH_UNAVAILABLE` when
 * every channel is unreachable — a transient dependency failure the caller may retry —
 * and a gateway timeout is a 503 with no envelope at all. Treating every 503 as "not
 * configured" told users an administrator had to act during an outage, and suppressed
 * the retry that would have recovered.
 */
export function isSearchProfileUnavailable(error: unknown): boolean {
  return ApiError.isApiError(error) && String(error.code) === 'PROFILE_UNAVAILABLE';
}

function isClientError(error: unknown): boolean {
  return ApiError.isApiError(error) && error.status >= 400 && error.status < 500;
}
