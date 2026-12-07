/**
 * Templates catalog API hooks.
 *
 * TanStack Query owns all server state: nothing here is copied into a
 * store, and the facet counts, sort, totals and degraded flag are read from the
 * server response rather than recomputed — the frontend computes no counts and no
 * eligibility.
 *
 * The catalog is **one list**: packages and standalone resources together, with
 * `content_type` as a facet in the rail. There is deliberately no per-type
 * endpoint here — two endpoints would give the surface two cursors and would make
 * every `content_type` count report only its own type.
 */
import { keepPreviousData, useInfiniteQuery, useQuery } from '@tanstack/react-query';

import { api } from '@/shared/api';
import { logger } from '@/utils/logger';

import type {
  CatalogEntry,
  CatalogListSummary,
  CatalogQueryInput,
  EntryDetail,
  ReleaseDetail,
} from '../types';

/** The one catalog listing route. Static routing — no per-call improvisation. */
const CATALOG_PATH = 'templates/catalog';

export const templateKeys = {
  all: ['templates'] as const,
  catalog: (query: CatalogQueryInput) => [...templateKeys.all, 'catalog', query] as const,
  categories: () => [...templateKeys.all, 'categories'] as const,
};

export interface CatalogPage {
  items: CatalogEntry[];
  nextCursor: string | null;
  hasMore: boolean;
  summary: CatalogListSummary;
}

/**
 * Build the query string.
 *
 * Facet axes are sent under their own name, comma-separated — the same spelling
 * the backend's closed enum uses. No axis is renamed or camelCased in transit.
 */
export function toSearchParams(query: CatalogQueryInput): URLSearchParams {
  const params = new URLSearchParams();
  if (query.q) params.set('q', query.q);
  if (query.sort) params.set('sort', query.sort);
  if (query.order) params.set('order', query.order);
  if (query.cursor) params.set('cursor', query.cursor);
  if (query.pageSize) params.set('page_size', String(query.pageSize));
  for (const [axis, values] of Object.entries(query.facets ?? {})) {
    if (values && values.length > 0) params.set(axis, values.join(','));
  }
  return params;
}

interface RawListResponse {
  data?: {
    items?: CatalogEntry[];
    pagination?: { nextCursor?: string | null; hasMore?: boolean };
  };
  meta?: { summary?: Partial<CatalogListSummary> };
}

const EMPTY_SUMMARY: CatalogListSummary = {
  facets: [],
  sort: 'name',
  degraded: false,
};

async function fetchCatalogPage(query: CatalogQueryInput): Promise<CatalogPage> {
  const search = toSearchParams(query).toString();
  const path = search ? `${CATALOG_PATH}?${search}` : CATALOG_PATH;
  const response = await api.get<RawListResponse>(path);

  const summary: CatalogListSummary = { ...EMPTY_SUMMARY, ...(response.meta?.summary ?? {}) };
  if (summary.degraded) {
    // Worth a breadcrumb: the page is intentionally feature-reduced, and
    // without this a support conversation looks like "search is broken".
    logger.warn('Templates catalog served in degraded mode', {
      withdrawn: summary.withdrawn,
      ordering: summary.ordering,
      omittedPartitions: summary.omittedPartitions,
    });
  }

  return {
    items: response.data?.items ?? [],
    nextCursor: response.data?.pagination?.nextCursor ?? null,
    hasMore: response.data?.pagination?.hasMore ?? false,
    summary,
  };
}

/**
 * The catalog listing, cursor-paginated.
 *
 * Infinite rather than paged because the listing has no total page count — the
 * grid's footer loads the next cursor, which is the contract the server actually
 * offers.
 */
export function useCatalogList(query: CatalogQueryInput = {}) {
  return useInfiniteQuery({
    queryKey: templateKeys.catalog(query),
    queryFn: ({ pageParam }) =>
      fetchCatalogPage(pageParam ? { ...query, cursor: pageParam } : query),
    initialPageParam: '' as string,
    getNextPageParam: (lastPage) => lastPage.nextCursor ?? undefined,
    // Every facet tick, keystroke and sort change is a NEW query key, and without
    // this the surface has no data for the ~300ms round trip: the grid, the facet
    // rail (its groups come from the response) and the count line all disappear
    // into a loading state and come back. That reads as the whole page reloading
    // on every click — on a filter rail, which is a control you use repeatedly.
    // Holding the previous answer keeps the rail stable enough to click twice.
    placeholderData: keepPreviousData,
    staleTime: 60 * 1000,
  });
}

/** Category counts for the requesting tenant. */
export function useCatalogCategories() {
  return useQuery({
    queryKey: templateKeys.categories(),
    queryFn: async () => {
      const response = await api.get<{
        data?: { categories?: { category: string; count: number }[] };
      }>('templates/categories');
      return response.data?.categories ?? [];
    },
    staleTime: 5 * 60 * 1000,
  });
}

// Entry detail

/**
 * Which plane an entry id belongs to.
 *
 * The catalog's row id carries the doc type, and the detail route needs it to
 * pick the read path. Guessing by trying one endpoint then the other would turn
 * every resource open into a 404 followed by a retry.
 *
 * **`internal_template` is deliberately absent, and is not an oversight.** The plane
 * exists server-side — it has preview and import routes — but it has no detail read and
 * no browse surface in this release: `GET /templates/catalog` returns packages and
 * resources only, and internal templates live behind their own `GET /templates` listing
 * that nothing renders yet. Widening this union would therefore add unreachable keys to
 * `DETAIL_PATHS` and `RELEASE_PATHS` pointing at endpoints that do not exist. The one
 * place the wider vocabulary does appear is `UpdateAvailabilityItem.entry.plane`, because currency
 * answers about resources a hydration job created from an internal template — and
 * `TemplateUpdateAvailabilityChip` handles that case by linking to the catalog index rather than
 * to a detail page it knows is absent.
 */
export type EntryPlane = 'package' | 'resource';

const DETAIL_PATHS: Record<EntryPlane, (id: string) => string> = {
  package: (id) => `templates/packages/${encodeURIComponent(id)}`,
  resource: (id) => `templates/resources/${encodeURIComponent(id)}`,
};

const RELEASE_PATHS: Record<EntryPlane, (id: string, version: string) => string> = {
  package: (id, version) =>
    `templates/packages/${encodeURIComponent(id)}/releases/${encodeURIComponent(version)}`,
  resource: (id, version) =>
    `templates/resources/${encodeURIComponent(id)}/releases/${encodeURIComponent(version)}`,
};

export const entryKeys = {
  detail: (plane: EntryPlane, id: string) => [...templateKeys.all, 'entry', plane, id] as const,
  release: (plane: EntryPlane, id: string, version: string) =>
    [...templateKeys.all, 'entry', plane, id, 'release', version] as const,
};

/** An entry root: what it is, what it requires, and whether this tenant is eligible. */
export function useEntryDetail(
  plane: EntryPlane,
  entryId: string,
  options: { enabled?: boolean } = {}
) {
  return useQuery({
    queryKey: entryKeys.detail(plane, entryId),
    queryFn: async (): Promise<EntryDetail> => {
      const response = await api.get<{ data?: EntryDetail }>(DETAIL_PATHS[plane](entryId));
      if (!response.data) throw new Error('Entry detail response carried no data');
      return response.data;
    },
    enabled: options.enabled ?? true,
    staleTime: 60 * 1000,
  });
}

/**
 * One release's full resolved contents.
 *
 * Disabled until a version is chosen rather than defaulting to "latest" here: the
 * root read already reports the release list and the page picks from it, so a
 * second opinion about which release is current could disagree with the picker.
 */
export function useReleaseDetail(plane: EntryPlane, entryId: string, version: string | null) {
  return useQuery({
    queryKey: entryKeys.release(plane, entryId, version ?? ''),
    queryFn: async (): Promise<ReleaseDetail> => {
      const response = await api.get<{ data?: ReleaseDetail }>(
        RELEASE_PATHS[plane](entryId, version as string)
      );
      if (!response.data) throw new Error('Release detail response carried no data');
      return response.data;
    },
    enabled: Boolean(version),
    staleTime: 60 * 1000,
  });
}
