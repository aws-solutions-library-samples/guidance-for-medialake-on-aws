/**
 * Storage tiering (asset-storage-tiering spec): where a representation's bytes sit and
 * asking to change it.
 *
 * `GET  /assets/{id}/storage`                              → per-representation facts
 * `POST /assets/{id}/tier` / `.../representations/{rep}/tier` → placement (`dryRun` previews)
 * `POST /assets/{id}/representations/{rep}/retrieve`       → make offline bytes readable
 * `GET  /assets/retrievals`                                → the caller's retrievals (`/me`)
 *
 * Every request answers before anything happens in S3: the connector Worker tags,
 * restores or copies the object and its storage events complete the request, so the
 * storage read model is polled while a request is in flight.
 */

import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { api } from '@/shared/api';
import type { ApiResponse } from '@/shared/api';
import { assetDetailKeys } from './keys';

export type StorageTier = 'online' | 'nearline' | 'offline';
export type Readability = 'readable' | 'offline' | 'retrieving' | 'retrieved';
export type RetrievalTier = 'Expedited' | 'Standard' | 'Bulk';

/** The classes a request may name behind the "Advanced" toggle. */
export const SELECTABLE_STORAGE_CLASSES = [
  'STANDARD',
  'INTELLIGENT_TIERING',
  'STANDARD_IA',
  'ONEZONE_IA',
  'GLACIER_IR',
  'GLACIER',
  'DEEP_ARCHIVE',
] as const;
export type StorageClass = (typeof SELECTABLE_STORAGE_CLASSES)[number];

export interface RetrievalOption {
  retrievalTier: RetrievalTier;
  waitMinutes: { low: number; high: number };
  /** False for an Intelligent-Tiering archive tier: S3 takes no duration there. */
  takesDays: boolean;
}

export interface PlacementRequestState {
  status: 'requested' | 'completed' | 'failed' | 'stalled' | 'expired' | 'superseded';
  kind: 'tier' | 'retrieve';
  requestId: string;
  requestedAt: string;
  requestedBy?: string | null;
  targetStorageClass?: string | null;
  targetTier?: StorageTier | null;
  retrievalTier?: RetrievalTier | null;
  days?: number | null;
  retrievalTierDowngraded?: boolean | null;
  bulkId?: string | null;
  error?: string | null;
}

export interface RepresentationStorage {
  representationId: string;
  purposes: string[];
  storageClass: string;
  accessTier?: string | null;
  storageTier: StorageTier;
  readability: Readability;
  restoreExpiry?: string | null;
  request?: PlacementRequestState | null;
  retrievalOptions: RetrievalOption[];
  locations: Array<{
    locationId?: string;
    componentId?: string;
    storageClass: string;
    storageTier: StorageTier;
    storageStatus: string;
    restoreExpiry?: string | null;
    tierTag?: string | null;
  }>;
}

export interface AssetStorage {
  assetId: string;
  storageTier: StorageTier;
  effectiveStorageClass: string;
  effectiveStorageStatus: string;
  connectorId?: string | null;
  tiering: { enabled: boolean; classes: Record<StorageTier, string>; writable: boolean };
  representations: RepresentationStorage[];
}

export interface TierWarning {
  code: string;
  message: string;
  days?: number;
  count?: number;
}

export interface TierItemOutcome {
  assetId: string;
  representationId: string;
  outcome: 'queued' | 'already_in_class' | 'already_readable' | 'refused';
  currentStorageClass: string;
  currentTier: StorageTier;
  targetStorageClass: string;
  targetTier: StorageTier;
  direction?: 'colder' | 'warmer';
  reason?: string;
  message?: string;
  warnings: TierWarning[];
  request?: PlacementRequestState | null;
}

export interface TierResponse {
  assetId: string;
  targetStorageClass: string;
  dryRun: boolean;
  items: TierItemOutcome[];
  summary: Record<string, number>;
}

export type TierSelector = { tier: StorageTier } | { storageClass: StorageClass };

export interface TierRequestBody {
  selector: TierSelector;
  includeDerived?: boolean;
  dryRun?: boolean;
  /** When set, only this representation moves. */
  representationId?: string;
}

export interface RetrieveResponse {
  assetId: string;
  representationId: string;
  status: 'requested' | 'already_readable';
  requestId?: string;
  retrievalTier?: RetrievalTier;
  days?: number | null;
  estimatedWaitMinutes?: { low: number; high: number } | null;
  duplicate?: boolean;
}

export const assetStorageKey = (assetId: string) =>
  [...assetDetailKeys.detail(assetId), 'storage'] as const;

/** How often a storage read polls while a placement or retrieval is in flight. */
export const STORAGE_REQUEST_POLL_MS = 60 * 1000;

function hasOpenRequest(storage: AssetStorage | undefined): boolean {
  return (storage?.representations ?? []).some(
    (rep) => rep.request?.status === 'requested' || rep.readability === 'retrieving'
  );
}

export function useAssetStorage(assetId: string | undefined, enabled = true) {
  return useQuery({
    queryKey: assetStorageKey(assetId ?? ''),
    queryFn: async () => {
      const response = await api.get<ApiResponse<AssetStorage>>(
        `assets/${encodeURIComponent(assetId!)}/storage`
      );
      return response.data;
    },
    enabled: !!assetId && enabled,
    staleTime: 15 * 1000,
    // A retrieval takes minutes to hours and a colder move up to a day: poll gently
    // while something is in flight so the rail sees it land.
    refetchInterval: (query) =>
      hasOpenRequest(query.state.data) ? STORAGE_REQUEST_POLL_MS : false,
  });
}

function tierBody(body: TierRequestBody) {
  return {
    ...body.selector,
    includeDerived: body.includeDerived ?? false,
    dryRun: body.dryRun ?? false,
  };
}

function tierPath(assetId: string, representationId?: string) {
  const base = `assets/${encodeURIComponent(assetId)}`;
  return representationId
    ? `${base}/representations/${encodeURIComponent(representationId)}/tier`
    : `${base}/tier`;
}

/** Preview or request a placement (asset-level, or one representation). */
export function useTierAsset(assetId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (body: TierRequestBody) => {
      const response = await api.post<ApiResponse<TierResponse>>(
        tierPath(assetId, body.representationId),
        tierBody(body)
      );
      return response.data;
    },
    onSuccess: (data) => {
      if (!data.dryRun) {
        void queryClient.invalidateQueries({ queryKey: assetStorageKey(assetId) });
        void queryClient.invalidateQueries({ queryKey: assetDetailKeys.detail(assetId) });
      }
    },
  });
}

export function useRetrieveRepresentation(assetId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (input: {
      representationId: string;
      retrievalTier?: RetrievalTier;
      days?: number | null;
    }) => {
      const body: Record<string, unknown> = {};
      if (input.retrievalTier) body.retrievalTier = input.retrievalTier;
      if (input.days != null) body.days = input.days;
      const response = await api.post<ApiResponse<RetrieveResponse>>(
        `assets/${encodeURIComponent(assetId)}/representations/${encodeURIComponent(input.representationId)}/retrieve`,
        body
      );
      return response.data;
    },
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: assetStorageKey(assetId) });
      void queryClient.invalidateQueries({ queryKey: assetDetailKeys.detail(assetId) });
      void queryClient.invalidateQueries({ queryKey: ['my-retrievals'] });
    },
  });
}

/**
 * The bulk placement answer. A dry run decides every item inline (`items`, one per
 * representation); a real request is queued (202) and answers only its counts, so the UI
 * reports how many assets were queued and the notification reports the outcome.
 */
export interface BulkTierResponse {
  bulkId: string | null;
  requestId: string;
  dryRun?: boolean;
  reused?: boolean;
  /** Present on a dry run only; a queued bulk reports counts until the worker decides. */
  items?: TierItemOutcome[];
  summary: Record<string, number>;
}

/** The most items a bulk dry run may preview (the route refuses more). */
export const BULK_TIER_PREVIEW_MAX = 500;

export interface BulkTierBody {
  /** Idempotency key: the same id re-presents the same bulk rather than queueing twice. */
  requestId: string;
  assetIds: string[];
  selector: TierSelector;
  includeDerived?: boolean;
  dryRun?: boolean;
}

/** The most assets one bulk placement takes (`MAX_BULK_ITEMS` on the route). */
export const BULK_TIER_MAX = 10_000;

/** `POST assets/bulk/tier`, once. */
export async function postBulkTier(body: BulkTierBody): Promise<BulkTierResponse> {
  const response = await api.post<ApiResponse<BulkTierResponse>>('assets/bulk/tier', {
    requestId: body.requestId,
    items: body.assetIds.map((assetId) => ({ assetId })),
    ...body.selector,
    includeDerived: body.includeDerived ?? false,
    dryRun: body.dryRun ?? false,
  });
  return response.data;
}

/**
 * Preview a placement of any number of assets (up to {@link BULK_TIER_MAX}). The route
 * decides at most {@link BULK_TIER_PREVIEW_MAX} per dry run, so the selection is sent in
 * chunks, one after another, and the decisions are joined. `onProgress` reports how many
 * assets have been decided; `signal` stops between chunks when the selection changes.
 */
export async function previewBulkTier(
  body: Omit<BulkTierBody, 'requestId' | 'dryRun'>,
  options: {
    onProgress?: (decided: number) => void;
    signal?: { cancelled: boolean };
    newRequestId?: () => string;
  } = {}
): Promise<TierItemOutcome[]> {
  const newId = options.newRequestId ?? (() => crypto.randomUUID());
  const items: TierItemOutcome[] = [];
  for (let start = 0; start < body.assetIds.length; start += BULK_TIER_PREVIEW_MAX) {
    if (options.signal?.cancelled) break;
    const chunk = body.assetIds.slice(start, start + BULK_TIER_PREVIEW_MAX);
    // Each dry run has its own id: a preview must never consume the bulk's idempotency key.
    const data = await postBulkTier({ ...body, assetIds: chunk, requestId: newId(), dryRun: true });
    items.push(...(data.items ?? []));
    options.onProgress?.(start + chunk.length);
  }
  return items;
}

/** Request a placement of many assets at once (`POST assets/bulk/tier`). */
export function useBulkTier() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: postBulkTier,
    onSuccess: (data, body) => {
      if (data.dryRun) return;
      for (const assetId of body.assetIds) {
        void queryClient.invalidateQueries({ queryKey: assetStorageKey(assetId) });
      }
    },
  });
}

/** One of the caller's retrievals, as `GET assets/retrievals` derives it. */
export interface MyRetrieval {
  assetId: string;
  assetTitle?: string | null;
  representationId: string;
  purposes: string[];
  storageClass: string;
  readability: Readability;
  restoreExpiry?: string | null;
  request: PlacementRequestState;
  /** The request time plus the longest documented wait for its speed. */
  estimatedReadyBy?: string | null;
}

export interface MyRetrievalList {
  items: MyRetrieval[];
  nextCursor?: string | null;
}

export const myRetrievalsKey = (pageSize: number) => ['my-retrievals', pageSize] as const;

/** Whether a retrieval is still on its way (the card polls while one is). */
export function isRetrievalInFlight(item: MyRetrieval): boolean {
  return item.request.status === 'requested' || item.readability === 'retrieving';
}

/**
 * The caller's retrievals, newest first, a page at a time (the profile page). Polls
 * gently while one on the first page is still on its way: S3 takes minutes to hours.
 */
export function useMyRetrievals(pageSize = 25, enabled = true) {
  return useInfiniteQuery({
    queryKey: myRetrievalsKey(pageSize),
    initialPageParam: null as string | null,
    queryFn: async ({ pageParam }) => {
      const searchParams: Record<string, string | number> = { limit: pageSize };
      if (pageParam) searchParams.cursor = pageParam;
      const response = await api.get<ApiResponse<MyRetrievalList>>('assets/retrievals', {
        searchParams,
      });
      return response.data;
    },
    getNextPageParam: (last) => last.nextCursor ?? null,
    enabled,
    refetchInterval: (query) =>
      (query.state.data?.pages[0]?.items ?? []).some(isRetrievalInFlight)
        ? STORAGE_REQUEST_POLL_MS
        : false,
  });
}

/** The shortest human label for a wait range in minutes (`1–5 min`, `3–5 h`, `1–2 days`). */
export function formatWaitMinutes(range: { low: number; high: number } | null | undefined) {
  if (!range) return '';
  const unit = (minutes: number) =>
    minutes < 60
      ? `${minutes} min`
      : minutes < 48 * 60
        ? `${Math.round(minutes / 60)} h`
        : `${Math.round(minutes / 1440)} d`;
  return `${unit(range.low)}–${unit(range.high)}`;
}
