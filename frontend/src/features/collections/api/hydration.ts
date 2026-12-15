/**
 * Batch hydration: turn the references a collection holds into what a card shows.
 *
 * Items are kept by reference, so a page of 250 needs 250 summaries. The old code made one
 * `GET assets/{id}` per asset; this reads them with the batch endpoints instead:
 *
 * - `POST assets/resolve` (`refs` form, `include: ['display']`), at most 100 refs per call.
 * - `POST entities/batch-get`, at most 100 ids per call.
 *
 * Each id is cached on its own under `collectionKeys.hydration.entry`, so a page that
 * overlaps an earlier one fetches only the ids it has not seen, and the same asset held by
 * two collections is fetched once. Ids are chunked in first-seen order, so appending a page
 * leaves the earlier chunks (and their query keys) unchanged.
 *
 * The result is a map `refKey -> { state, summary }` where `state` is `found`, `not_found`,
 * `no_access` or `trashed`. An id the server failed to look up is left out of the map rather
 * than cached as an answer, and is retried on the next read.
 */

import { useQueries, useQueryClient, type QueryClient } from '@tanstack/react-query';
import { api, type ApiResponse } from '@/shared/api';
import { hydrationTarget, mapAssetResult, mapEntityResult } from '../mappers/hydration';
import type {
  AssetResolveResult,
  EntityBatchResult,
  HydratedItem,
  HydrationInput,
  HydrationMap,
} from '../types';
import { collectionKeys } from './keys';

/** Refs per `assets/resolve` call (the endpoint's `MAX_RESOLVE_REFS`). */
export const ASSET_RESOLVE_CHUNK = 100;
/** Ids per `entities/batch-get` call. */
export const ENTITY_BATCH_CHUNK = 100;
/** Items on one page of the items list. */
export const HYDRATION_PAGE_ITEMS = 250;

export const HYDRATION_STALE_MS = 5 * 60 * 1000;

type Kind = 'asset' | 'entity';

/** Split `items` into consecutive groups of at most `size`. */
export function chunk<T>(items: readonly T[], size: number): T[][] {
  const out: T[][] = [];
  for (let i = 0; i < items.length; i += size) out.push(items.slice(i, i + size));
  return out;
}

/** Unique ids in first-seen order. */
export function uniqueIds(ids: readonly string[]): string[] {
  return [...new Set(ids)];
}

const chunkSize = (kind: Kind) => (kind === 'asset' ? ASSET_RESOLVE_CHUNK : ENTITY_BATCH_CHUNK);

/** One `assets/resolve` call for at most `ASSET_RESOLVE_CHUNK` ids. */
export async function resolveAssetChunk(
  ids: readonly string[]
): Promise<Record<string, HydratedItem>> {
  if (ids.length > ASSET_RESOLVE_CHUNK) {
    throw new RangeError(`at most ${ASSET_RESOLVE_CHUNK} refs per assets/resolve call`);
  }
  const response = await api.post<ApiResponse<{ results: AssetResolveResult[] }>>(
    'assets/resolve',
    { refs: ids.map((assetId) => ({ kind: 'asset', assetId })), include: ['display'] }
  );
  const out: Record<string, HydratedItem> = {};
  response.data.results.forEach((result, index) => {
    const echoed = result.ref?.assetId;
    const id = typeof echoed === 'string' ? echoed : ids[index];
    const mapped = mapAssetResult(result);
    if (id && mapped) out[id] = mapped;
  });
  return out;
}

/** One `entities/batch-get` call for at most `ENTITY_BATCH_CHUNK` ids. */
export async function getEntityChunk(
  ids: readonly string[]
): Promise<Record<string, HydratedItem>> {
  if (ids.length > ENTITY_BATCH_CHUNK) {
    throw new RangeError(`at most ${ENTITY_BATCH_CHUNK} ids per entities/batch-get call`);
  }
  const response = await api.post<ApiResponse<{ results: EntityBatchResult[] }>>(
    'entities/batch-get',
    { entityIds: ids }
  );
  const out: Record<string, HydratedItem> = {};
  for (const result of response.data.results) out[result.entityId] = mapEntityResult(result);
  return out;
}

function isFresh(queryClient: QueryClient, key: readonly unknown[]): boolean {
  const state = queryClient.getQueryState(key);
  return state?.data !== undefined && Date.now() - state.dataUpdatedAt < HYDRATION_STALE_MS;
}

/**
 * Entries for `ids`, fetching only the ones that are not cached and fresh. Every fetched
 * answer is written to its own cache entry.
 */
export async function fetchHydrationEntries(
  queryClient: QueryClient,
  kind: Kind,
  ids: readonly string[]
): Promise<Record<string, HydratedItem>> {
  const out: Record<string, HydratedItem> = {};
  const missing: string[] = [];
  for (const id of uniqueIds(ids)) {
    const key = collectionKeys.hydration.entry(kind, id);
    if (isFresh(queryClient, key)) {
      out[id] = queryClient.getQueryData<HydratedItem>(key)!;
    } else {
      missing.push(id);
    }
  }
  for (const group of chunk(missing, chunkSize(kind))) {
    const fetched = kind === 'asset' ? await resolveAssetChunk(group) : await getEntityChunk(group);
    for (const [id, item] of Object.entries(fetched)) {
      queryClient.setQueryData(collectionKeys.hydration.entry(kind, id), item);
      out[id] = item;
    }
  }
  return out;
}

/** The distinct fetch targets of a set of items, per kind, in first-seen order. */
export function planHydration(inputs: readonly HydrationInput[]): Record<Kind, string[][]> {
  const ids: Record<Kind, string[]> = { asset: [], entity: [] };
  for (const input of inputs) {
    const target = hydrationTarget(input);
    ids[target.kind].push(target.id);
  }
  return {
    asset: chunk(uniqueIds(ids.asset), ASSET_RESOLVE_CHUNK),
    entity: chunk(uniqueIds(ids.entity), ENTITY_BATCH_CHUNK),
  };
}

/** Pure join of fetched entries back onto the items, keyed by `refKey`. */
export function buildHydrationMap(
  inputs: readonly HydrationInput[],
  entries: Record<Kind, Record<string, HydratedItem>>
): HydrationMap {
  const map: HydrationMap = {};
  for (const input of inputs) {
    const target = hydrationTarget(input);
    const entry = entries[target.kind][target.id];
    if (entry) map[input.refKey] = entry;
  }
  return map;
}

export interface UseHydratedItemsResult {
  map: HydrationMap;
  /** Nothing has arrived yet for a non-empty input. */
  isLoading: boolean;
  /** Any chunk is in flight. */
  isFetching: boolean;
  isError: boolean;
}

/**
 * Hydrate a page (or several) of items. Pass every item currently on screen; the hook
 * dedups ids, chunks them and reuses cached entries.
 */
export function useHydratedItems(
  inputs: readonly HydrationInput[],
  options: { enabled?: boolean } = {}
): UseHydratedItemsResult {
  const queryClient = useQueryClient();
  const enabled = options.enabled ?? true;
  const plan = planHydration(inputs);
  const requests = [
    ...plan.asset.map((ids) => ({ kind: 'asset' as const, ids })),
    ...plan.entity.map((ids) => ({ kind: 'entity' as const, ids })),
  ];

  const results = useQueries({
    queries: requests.map(({ kind, ids }) => ({
      queryKey: collectionKeys.hydration.chunk(kind, ids),
      queryFn: () => fetchHydrationEntries(queryClient, kind, ids),
      enabled,
      staleTime: HYDRATION_STALE_MS,
    })),
  });

  const entries: Record<Kind, Record<string, HydratedItem>> = { asset: {}, entity: {} };
  requests.forEach(({ kind }, index) => Object.assign(entries[kind], results[index]?.data ?? {}));
  const map = buildHydrationMap(inputs, entries);

  return {
    map,
    isLoading: requests.length > 0 && results.some((r) => r.isLoading),
    isFetching: results.some((r) => r.isFetching),
    isError: results.some((r) => r.isError),
  };
}

/** Hydrate one reference. */
export function useHydratedItem(input: HydrationInput | null | undefined) {
  const { map, isLoading } = useHydratedItems(input ? [input] : []);
  return { item: input ? map[input.refKey] : undefined, isLoading };
}
