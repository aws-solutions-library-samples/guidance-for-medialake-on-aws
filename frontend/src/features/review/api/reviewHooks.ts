/**
 * Review API hooks.
 *
 * `createResourceHooks` covers list/detail/CRUD against `reviews`; the custom
 * hooks below cover queues (contents, members, Next, claims), saved filters and
 * review types. TanStack Query owns
 * all server state; no client-side re-sort — the API returns the
 * order (priority, then SLA proximity).
 *
 * All paths are leading-slash-free (Ky `prefixUrl` requirement) and the wire is
 * the platform envelope (`data.items` + `data.pagination`).
 */

import {
  hashKey,
  useInfiniteQuery,
  useQuery,
  useMutation,
  useQueryClient,
  keepPreviousData,
} from '@tanstack/react-query';
import {
  api,
  ApiError,
  createResourceHooks,
  type ApiItemsResponse,
  type ApiListResponse,
  type ApiResponse,
} from '@/shared/api';
import type {
  CreateReviewInput,
  FilterInput,
  QueueInput,
  QueueMember,
  Review,
  ReviewDirectory,
  ReviewFilter,
  ReviewFilters,
  ReviewListSummary,
  ReviewQueue,
  ReviewType,
  ReviewTypeInput,
} from '../types/review';
import { reviewCustomKeys, reviewKeys, reviewTypeKeys } from './reviewKeys';

// CRUD / list / detail (createResourceHooks, basePath 'reviews')

const reviewHooks = createResourceHooks<Review, unknown, unknown, ReviewFilters>({
  name: 'Review',
  basePath: 'reviews',
  keys: reviewKeys,
  keyField: 'reviewId',
  // The read store (projection) lags DynamoDB slightly; keep server state fresh.
  staleTime: 30 * 1000,
});

export const useReviews = reviewHooks.useList;
export const useReview = reviewHooks.useDetail;
export const useCreateReview = reviewHooks.useCreate;
export const useUpdateReview = reviewHooks.useUpdate;
export const useDeleteReview = reviewHooks.useDelete;
export const reviewResourceHooks = reviewHooks;

/**
 * Reviews requested by the current user (`GET reviews?requestedBy=me`) — the
 * "Created by me" view.
 */
/** A reviews listing page + its whole-collection summary (`meta.summary`). */
export interface ReviewListResult {
  items: Review[];
  summary: ReviewListSummary | null;
}

/** Server list envelope with the reviews `meta.summary` extension. */
type ReviewListEnvelope = ApiListResponse<Review> & {
  meta?: { summary?: ReviewListSummary };
};

export function useRequestedByMeReviews(
  filters: Omit<ReviewFilters, 'requestedBy'> = {},
  enabled = true
) {
  return useInfiniteQuery({
    queryKey: reviewCustomKeys.requestedByMe(filters),
    queryFn: async ({ pageParam }: { pageParam: string | null }) => {
      const params = new URLSearchParams();
      params.set('requestedBy', 'me');
      if (filters.status) params.set('status', filters.status);
      if (filters.type) params.set('type', filters.type);
      if (filters.priority) params.set('priority', filters.priority);
      if (filters.q) params.set('q', filters.q);
      if (pageParam) params.set('cursor', pageParam);
      const response = await api.get<ReviewListEnvelope>(`reviews?${params}`);
      return {
        items: response.data.items,
        nextCursor: response.data.pagination.nextCursor,
        hasMore: response.data.pagination.hasMore,
        summary: response.meta?.summary ?? null,
      };
    },
    initialPageParam: null as string | null,
    getNextPageParam: (lastPage) => (lastPage.hasMore ? lastPage.nextCursor : null),
    enabled,
    placeholderData: keepPreviousData,
    staleTime: 30 * 1000,
    select: (data) => ({
      items: data.pages.flatMap((p) => p.items),
      summary: data.pages[0]?.summary ?? null,
    }),
  });
}

// Paged review listings with the whole-collection summary (`meta.summary`)

export interface QueueContentsResult {
  items: Review[];
  /** Whole-listing tallies (`meta.summary`) — null when the projection is down. */
  summary: ReviewListSummary | null;
}

function usePagedReviews(
  queryKey: readonly unknown[],
  path: string,
  params: Record<string, string | null | undefined>,
  enabled: boolean
) {
  return useInfiniteQuery({
    queryKey,
    queryFn: async ({ pageParam }: { pageParam: string | null }) => {
      const search = new URLSearchParams();
      for (const [key, value] of Object.entries(params)) if (value) search.set(key, value);
      if (pageParam) search.set('cursor', pageParam);
      const query = search.toString();
      const response = await api.get<ReviewListEnvelope>(query ? `${path}?${query}` : path);
      return {
        items: response.data.items,
        nextCursor: response.data.pagination.nextCursor,
        hasMore: response.data.pagination.hasMore,
        summary: response.meta?.summary ?? null,
      };
    },
    initialPageParam: null as string | null,
    getNextPageParam: (lastPage) => (lastPage.hasMore ? lastPage.nextCursor : null),
    enabled,
    placeholderData: keepPreviousData,
    staleTime: 30 * 1000,
    select: (data): QueueContentsResult => ({
      items: data.pages.flatMap((p) => p.items),
      summary: data.pages[0]?.summary ?? null,
    }),
  });
}

/** Which of a queue's open reviews to list: all, waiting (unassigned) or assigned. */
export type QueueAssignedFilter = 'all' | 'waiting' | 'assigned';

/**
 * A queue's open reviews in queue order (`GET reviews/queues/{id}/reviews`), read from the
 * authoritative store, never re-sorted on the client.
 */
export function useQueueReviews(
  queueId: string | null,
  assigned: QueueAssignedFilter = 'all',
  options: { enabled?: boolean } = {}
) {
  const assignedParam = assigned === 'waiting' ? 'false' : assigned === 'assigned' ? 'true' : null;
  return usePagedReviews(
    reviewCustomKeys.queueContents(queueId ?? '', assigned),
    `reviews/queues/${queueId}/reviews`,
    { assigned: assignedParam },
    Boolean(queueId) && (options.enabled ?? true)
  );
}

/** A saved filter's reviews (`GET reviews/filters/{id}/reviews`), with free-text search. */
export function useFilterReviews(
  filterId: string | null,
  q: string | null,
  options: { enabled?: boolean } = {}
) {
  return usePagedReviews(
    reviewCustomKeys.filterContents(filterId ?? '', q),
    `reviews/filters/${filterId}/reviews`,
    { q },
    Boolean(filterId) && (options.enabled ?? true)
  );
}

// Queues — GET reviews/queues (members and admins; advisory counts)

/**
 * The queues the caller can see: every queue for an admin, otherwise the ones they are a
 * member of (directly or through a team). `counts` is advisory and absent when the
 * search projection is unavailable.
 */
export function useReviewQueues(options: { enabled?: boolean } = {}) {
  return useQuery<ReviewQueue[], Error>({
    queryKey: reviewCustomKeys.queues(),
    queryFn: async () => {
      const response = await api.get<ApiItemsResponse<ReviewQueue>>('reviews/queues');
      return response.data.items;
    },
    enabled: options.enabled ?? true,
    staleTime: 60 * 1000,
  });
}

// Filters — GET reviews/filters (system, shared and the caller's own)

export function useReviewFiltersList() {
  return useQuery<ReviewFilter[], Error>({
    queryKey: reviewCustomKeys.filters(),
    queryFn: async () => {
      const response = await api.get<ApiItemsResponse<ReviewFilter>>('reviews/filters');
      return response.data.items;
    },
    staleTime: 60 * 1000,
  });
}

// Review types — GET reviews/types

export function useReviewTypes() {
  return useQuery<ReviewType[], Error>({
    queryKey: reviewCustomKeys.types(),
    queryFn: async () => {
      const response = await api.get<ApiItemsResponse<ReviewType>>('reviews/types');
      return response.data.items;
    },
    staleTime: 5 * 60 * 1000,
  });
}

// Review type admin CRUD — POST/PUT/DELETE reviews/types (F2, reviews:admin)

/**
 * Invalidate every cache that reflects review types: the admin list (`types()`),
 * the CRUD-keyed lists, and the create-review modal's active-types dropdown.
 */
async function invalidateReviewTypes(
  queryClient: ReturnType<typeof useQueryClient>
): Promise<void> {
  await Promise.all([
    queryClient.invalidateQueries({ queryKey: reviewCustomKeys.types() }),
    queryClient.invalidateQueries({ queryKey: reviewTypeKeys.all }),
  ]);
}

/** Create a review type (`POST reviews/types`). Server mints the id when omitted. */
export function useCreateReviewType() {
  const queryClient = useQueryClient();
  return useMutation<ReviewType, ApiError, ReviewTypeInput>({
    mutationFn: async (input) => {
      try {
        const response = await api.post<ApiResponse<ReviewType>>('reviews/types', input);
        return response.data;
      } catch (error) {
        throw ApiError.fromUnknown(error);
      }
    },
    onSuccess: () => invalidateReviewTypes(queryClient),
  });
}

/**
 * Update a review type (`PUT reviews/types/{typeId}`). For built-in (`isSystem`)
 * types the backend honors only `isActive` (deactivate-only) — the UI
 * enforces the same by disabling the other fields.
 */
export function useUpdateReviewType() {
  const queryClient = useQueryClient();
  return useMutation<ReviewType, ApiError, { typeId: string; data: ReviewTypeInput }>({
    mutationFn: async ({ typeId, data }) => {
      try {
        const response = await api.put<ApiResponse<ReviewType>>(`reviews/types/${typeId}`, data);
        return response.data;
      } catch (error) {
        throw ApiError.fromUnknown(error);
      }
    },
    onSuccess: () => invalidateReviewTypes(queryClient),
  });
}

/**
 * Delete (deactivate) a review type (`DELETE reviews/types/{typeId}`, 204).
 * Non-system types soft-delete; the backend 403s on system types — the UI hides
 * delete for those.
 */
export function useDeleteReviewType() {
  const queryClient = useQueryClient();
  return useMutation<void, ApiError, string>({
    mutationFn: async (typeId) => {
      try {
        await api.delete(`reviews/types/${typeId}`);
      } catch (error) {
        throw ApiError.fromUnknown(error);
      }
    },
    onSuccess: () => invalidateReviewTypes(queryClient),
  });
}

// Queue admin — POST/PUT/DELETE reviews/queues, PUT members (reviews:admin)

async function invalidateQueues(queryClient: ReturnType<typeof useQueryClient>): Promise<void> {
  await queryClient.invalidateQueries({ queryKey: reviewCustomKeys.queues() });
}

function mutation<TInput, TOutput>(
  run: (input: TInput) => Promise<TOutput>,
  onSuccess: (queryClient: ReturnType<typeof useQueryClient>, output: TOutput) => Promise<void>
) {
  return function useIt() {
    const queryClient = useQueryClient();
    return useMutation<TOutput, ApiError, TInput>({
      mutationFn: async (input) => {
        try {
          return await run(input);
        } catch (error) {
          throw ApiError.fromUnknown(error);
        }
      },
      onSuccess: (output) => onSuccess(queryClient, output),
    });
  };
}

/** Create a queue (`POST reviews/queues`). It starts with no members. */
export const useCreateReviewQueue = mutation<QueueInput, ReviewQueue>(
  async (input) => (await api.post<ApiResponse<ReviewQueue>>('reviews/queues', input)).data,
  (qc) => invalidateQueues(qc)
);

/** Update a queue's settings (`PUT reviews/queues/{id}`, version-guarded). */
export const useUpdateReviewQueue = mutation<{ queueId: string; data: QueueInput }, ReviewQueue>(
  async ({ queueId, data }) =>
    (await api.put<ApiResponse<ReviewQueue>>(`reviews/queues/${queueId}`, data)).data,
  (qc) => invalidateQueues(qc)
);

/** Delete an empty custom queue (`DELETE reviews/queues/{id}`, 204; 409 when not empty). */
export const useDeleteReviewQueue = mutation<{ queueId: string; expectedVersion: number }, void>(
  async ({ queueId, expectedVersion }) => {
    await api.delete(`reviews/queues/${queueId}?expectedVersion=${expectedVersion}`);
  },
  (qc) => invalidateQueues(qc)
);

/** Replace a queue's members as a set (`PUT reviews/queues/{id}/members`, version-guarded). */
export const useReplaceQueueMembers = mutation<
  { queueId: string; members: QueueMember[]; expectedVersion: number },
  ReviewQueue
>(
  async ({ queueId, members, expectedVersion }) =>
    (
      await api.put<ApiResponse<ReviewQueue>>(`reviews/queues/${queueId}/members`, {
        members,
        expectedVersion,
      })
    ).data,
  (qc) => invalidateQueues(qc)
);

// Filter writes — POST/PUT/DELETE reviews/filters (shared ones need reviews:admin)

async function invalidateFilters(queryClient: ReturnType<typeof useQueryClient>): Promise<void> {
  await queryClient.invalidateQueries({ queryKey: reviewCustomKeys.filters() });
}

export const useCreateReviewFilter = mutation<FilterInput, ReviewFilter>(
  async (input) => (await api.post<ApiResponse<ReviewFilter>>('reviews/filters', input)).data,
  (qc) => invalidateFilters(qc)
);

export const useUpdateReviewFilter = mutation<
  { filterId: string; data: FilterInput },
  ReviewFilter
>(
  async ({ filterId, data }) =>
    (await api.put<ApiResponse<ReviewFilter>>(`reviews/filters/${filterId}`, data)).data,
  (qc) => invalidateFilters(qc)
);

export const useDeleteReviewFilter = mutation<string, void>(
  async (filterId) => {
    await api.delete(`reviews/filters/${filterId}`);
  },
  (qc) => invalidateFilters(qc)
);

// Queue work — Next, claim, release, move

/** Refresh everything a change of who holds a review affects. */
async function invalidateWork(
  queryClient: ReturnType<typeof useQueryClient>,
  review: Review | null
): Promise<void> {
  if (review) queryClient.setQueryData(reviewKeys.detail(review.reviewId), review);
  await Promise.all([
    queryClient.invalidateQueries({ queryKey: reviewCustomKeys.queues() }),
    queryClient.invalidateQueries({ queryKey: reviewCustomKeys.queueContentsAll() }),
    queryClient.invalidateQueries({ queryKey: reviewCustomKeys.filterContentsAll() }),
    queryClient.invalidateQueries({ queryKey: reviewCustomKeys.filters() }),
  ]);
}

/**
 * Claim the next review the caller can take from a queue (`POST reviews/queues/{id}/next`).
 * Resolves to `null` when there is nothing to take (the API answers `{}`).
 */
export const useNextReview = mutation<string, Review | null>(
  async (queueId) => {
    const response = await api.post<ApiResponse<Review | Record<string, never>>>(
      `reviews/queues/${queueId}/next`
    );
    const data = response.data;
    return data && 'reviewId' in data ? (data as Review) : null;
  },
  (qc, review) => invalidateWork(qc, review)
);

/**
 * Claim a review (`POST reviews/{id}/claim`); claiming one the caller already holds renews
 * the lease, which is how the review page keeps a claim alive. 409 `CLAIM_TAKEN` when
 * someone else holds it.
 */
export const useClaimReview = mutation<string, Review>(
  async (reviewId) => (await api.post<ApiResponse<Review>>(`reviews/${reviewId}/claim`)).data,
  (qc, review) => invalidateWork(qc, review)
);

/** Give a claimed review back to its queue (`POST reviews/{id}/release`). */
export const useReleaseReview = mutation<string, Review>(
  async (reviewId) => (await api.post<ApiResponse<Review>>(`reviews/${reviewId}/release`)).data,
  (qc, review) => invalidateWork(qc, review)
);

/** Move a review to another queue, unassigned (`POST reviews/{id}/move`). */
export const useMoveReview = mutation<
  { reviewId: string; queueId: string; expectedVersion?: number },
  Review
>(
  async ({ reviewId, queueId, expectedVersion }) =>
    (await api.post<ApiResponse<Review>>(`reviews/${reviewId}/move`, { queueId, expectedVersion }))
      .data,
  (qc, review) => invalidateWork(qc, review)
);

// Create review — POST reviews (with the duplicate flow)

/**
 * Create a review (`POST reviews`). On a 409 `DUPLICATE_REVIEW` the caller can
 * resubmit the same input with `allowDuplicate: true` to force creation.
 * On a 422 `SELF_REVIEW_FORBIDDEN` / `NO_VALID_REVIEWERS` the caller
 * surfaces a friendly message. We invalidate the review lists and the
 * asset-scoped timeline so the new review appears immediately.
 */
export function useCreateReviewRequest() {
  const queryClient = useQueryClient();
  return useMutation<Review, ApiError, CreateReviewInput>({
    mutationFn: async (input) => {
      try {
        const response = await api.post<ApiResponse<Review>>('reviews', input);
        return response.data;
      } catch (error) {
        throw ApiError.fromUnknown(error);
      }
    },
    onSuccess: (created) => {
      // The asset-scoped list (`reviews?assetId=…`) is served from a projection that lags
      // the write by a few seconds, so an immediate refetch still came back empty and the
      // asset panel said "No reviews for this asset yet." next to "Review requested.".
      // Put the new review into those lists now and mark them stale WITHOUT refetching; the
      // next mount reads the projection once it has caught up.
      const assetIds = new Set((created.assets ?? []).map((a) => a.assetId));
      const patched = new Set<string>();
      for (const [key, data] of queryClient.getQueriesData<Review[]>({
        queryKey: reviewKeys.lists(),
      })) {
        const filters = key[2] as { assetId?: string } | undefined;
        if (!filters?.assetId || !assetIds.has(filters.assetId) || !Array.isArray(data)) continue;
        // List projections may carry the id as `id` rather than `reviewId`.
        const listed = data.some(
          (r) => (r.reviewId ?? (r as { id?: string }).id) === created.reviewId
        );
        if (!listed) queryClient.setQueryData<Review[]>(key, [created, ...data]);
        patched.add(hashKey(key));
        void queryClient.invalidateQueries({ queryKey: key, exact: true, refetchType: 'none' });
      }
      void queryClient.invalidateQueries({
        queryKey: reviewKeys.lists(),
        predicate: (q) => !patched.has(q.queryHash),
      });
    },
  });
}

// People directory — GET reviews/directory (non-admin pickers and name labels)

/**
 * People and teams for review surfaces. Served by the Reviews service on its own identity,
 * so every role that can read reviews gets names and pickers (the admin `users` list
 * returned 403 for editors). Names change rarely: cached for the session.
 */
export function useReviewDirectory(options: { enabled?: boolean } = {}) {
  return useQuery<ReviewDirectory, ApiError>({
    queryKey: reviewCustomKeys.directory(),
    queryFn: async () => {
      const response = await api.get<ApiResponse<ReviewDirectory>>('reviews/directory');
      return response.data;
    },
    enabled: options.enabled ?? true,
    staleTime: 10 * 60 * 1000,
  });
}
