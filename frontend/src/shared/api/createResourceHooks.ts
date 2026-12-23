'use no memo';

/**
 * Resource Hooks Factory
 *
 * Generates standardized React Query hooks for CRUD operations.
 * Provides consistent patterns for:
 * - List queries with filtering and pagination
 * - Infinite scroll queries
 * - Detail queries
 * - Create/Update/Delete mutations with optimistic updates
 * - Cache invalidation
 *
 * @deprecated This simple factory is deprecated for new code.
 *
 * **For new features, use the flexible API hooks:**
 * - Action endpoints: {@link createFlexibleActionMutation}
 * - Batch operations: {@link createBatchOperation}
 *
 * This factory remains for backward compatibility with existing code.
 * See {@link file://./FLEXIBLE_HOOKS.md} for migration guide.
 *
 * @example
 * ```ts
 * // Define hooks for a resource
 * const assetHooks = createResourceHooks<Asset, CreateAssetInput, UpdateAssetInput>({
 *   name: 'Asset',
 *   basePath: '/assets',
 *   keys: assetKeys,
 * });
 *
 * // Export individual hooks
 * export const {
 *   useList: useAssets,
 *   useDetail: useAsset,
 *   useCreate: useCreateAsset,
 *   useUpdate: useUpdateAsset,
 *   useDelete: useDeleteAsset,
 * } = assetHooks;
 *
 * // Use in components
 * function AssetList() {
 *   const { data, isLoading } = useAssets({ status: 'active' });
 *   const createAsset = useCreateAsset();
 *   // ...
 * }
 * ```
 */

import {
  useQuery,
  useMutation,
  useInfiniteQuery,
  useQueryClient,
  type UseQueryOptions,
  type UseMutationOptions,
  type UseInfiniteQueryOptions,
  type InfiniteData,
  type QueryClient,
} from '@tanstack/react-query';
import { api } from './apiClient';
import { ApiError } from './errors';
import type {
  ApiResponse,
  ApiItemsResponse,
  ApiListResponse,
  QueryKeyFactory,
  OptimisticContext,
  BaseEntity,
} from './types';
import {
  DEFAULT_RECONCILE_DELAY_MS,
  getEntityKey,
  insertEntityIntoLists,
  patchEntityInLists,
  removeEntityFromLists,
  restoreLists,
  scheduleListReconcile,
  snapshotLists,
} from './optimisticListCache';
import { logger } from '@/utils/logger';

// Configuration Types

/**
 * Configuration for creating resource hooks
 */
export interface ResourceHooksConfig<
  TEntity extends Partial<BaseEntity>,
  TCreate = Omit<TEntity, keyof BaseEntity>,
  TUpdate = Partial<TCreate>,
  TFilters = Record<string, unknown>,
> {
  /** Resource name for logging (e.g., 'Asset', 'Collection') */
  name: string;

  /** Base API path (e.g., '/assets', '/collections') */
  basePath: string;

  /** Query key factory from createQueryKeys */
  keys: QueryKeyFactory<TFilters>;

  /** Transform API response to entity (optional) */
  transformResponse?: (data: unknown) => TEntity;

  /** Transform entity to API request (optional) */
  transformRequest?: (data: TCreate | TUpdate) => unknown;

  /** Descriptive ID field name for cache key resolution (default: 'id') */
  keyField?: string;

  /** Default stale time in ms (default: 5 minutes) */
  staleTime?: number;

  /** Enable optimistic updates for mutations (default: true) */
  optimisticUpdates?: boolean;

  /**
   * HTTP method for the update mutation (default: 'patch').
   * Set 'put' for resources whose backend registers PUT /{basePath}/{id} —
   * the edge authorizer route table is fail-closed per (method, path), so a
   * PATCH against a PUT-only route is rejected with 403 before the handler.
   */
  updateMethod?: 'patch' | 'put';

  /** Default page size for list queries (default: 20) */
  defaultPageSize?: number;

  /**
   * Delay (ms) before reconciling list caches with the server after a
   * mutation. Must exceed the read-store (OpenSearch) projection SLA so the
   * reconciling refetch reflects the change instead of racing it.
   * Default: {@link DEFAULT_RECONCILE_DELAY_MS}. Only used when
   * `optimisticUpdates` is enabled.
   */
  reconcileDelayMs?: number;

  /**
   * Decide whether a newly-created entity belongs in a list view with the
   * given filters. Return `false` to skip optimistic insertion into that
   * filtered/sorted view (e.g. don't inject a `type=organization` row into a
   * `type=person` list). Defaults to a shallow filter-equality heuristic.
   */
  matchesListFilter?: (entity: TEntity, filters: TFilters) => boolean;

  /**
   * Comparator used to position an optimistically-inserted row within the
   * first page / flat list. Omit to prepend (top), which is correct for
   * recency-sorted lists. Return `< 0` when `a` should sort before `b`.
   */
  listInsertComparator?: (a: TEntity, b: TEntity, filters: TFilters) => number;
}

/**
 * Return type for resource hooks
 */
/**
 * Options of a list or detail read: the React Query options, plus the statuses that are expected
 * for this one read. The API client does not report those to its global error handler; every
 * other status is reported as usual. The caller still gets the error and decides what to show.
 */
export type ResourceReadOptions<TData> = Omit<
  UseQueryOptions<TData, ApiError>,
  'queryKey' | 'queryFn'
> & { expectedStatuses?: readonly number[] };

export interface ResourceHooks<TEntity extends Partial<BaseEntity>, TCreate, TUpdate, TFilters> {
  // Query Hooks

  /**
   * Fetch a list of entities with optional filters
   */
  useList: (
    filters?: TFilters,
    options?: ResourceReadOptions<TEntity[]>
  ) => ReturnType<typeof useQuery<TEntity[], ApiError>>;

  /**
   * Fetch an infinite list with cursor-based pagination
   */
  useInfiniteList: (
    filters?: TFilters,
    options?: Omit<
      UseInfiniteQueryOptions<ApiListResponse<TEntity>, ApiError>,
      'queryKey' | 'queryFn' | 'getNextPageParam' | 'initialPageParam'
    > & { pageSize?: number }
  ) => ReturnType<
    typeof useInfiniteQuery<
      ApiListResponse<TEntity>,
      ApiError,
      InfiniteData<ApiListResponse<TEntity>>,
      readonly unknown[],
      string | undefined
    >
  >;

  /**
   * Fetch a single entity by ID
   */
  useDetail: (
    id: string | null | undefined,
    options?: ResourceReadOptions<TEntity>
  ) => ReturnType<typeof useQuery<TEntity, ApiError>>;

  // Mutation Hooks

  /**
   * Create a new entity
   */
  useCreate: (
    options?: UseMutationOptions<TEntity, ApiError, TCreate>
  ) => ReturnType<typeof useMutation<TEntity, ApiError, TCreate>>;

  /**
   * Update an existing entity
   */
  useUpdate: (
    options?: UseMutationOptions<
      TEntity,
      ApiError,
      { id: string; data: TUpdate },
      OptimisticContext<TEntity>
    >
  ) => ReturnType<
    typeof useMutation<TEntity, ApiError, { id: string; data: TUpdate }, OptimisticContext<TEntity>>
  >;

  /**
   * Delete an entity
   */
  useDelete: (
    options?: UseMutationOptions<void, ApiError, string, OptimisticContext<TEntity>>
  ) => ReturnType<typeof useMutation<void, ApiError, string, OptimisticContext<TEntity>>>;

  // Utility Functions

  /**
   * Prefetch a detail query
   */
  prefetchDetail: (queryClient: QueryClient, id: string) => Promise<void>;

  /**
   * Invalidate all queries for this resource
   */
  invalidateAll: (queryClient: QueryClient) => Promise<void>;

  /**
   * Invalidate all list queries for this resource
   */
  invalidateLists: (queryClient: QueryClient) => Promise<void>;

  /**
   * Set detail data in cache (useful after mutations)
   */
  setDetailData: (queryClient: QueryClient, id: string, data: TEntity) => void;

  /**
   * Get query keys for external use
   */
  keys: QueryKeyFactory<TFilters>;
}

// Factory Implementation

/**
 * Creates a complete set of React Query hooks for a resource.
 *
 * @param config - Configuration for the resource
 * @returns Object containing all CRUD hooks and utilities
 */
export function createResourceHooks<
  TEntity extends Partial<BaseEntity>,
  TCreate = Omit<TEntity, keyof BaseEntity>,
  TUpdate = Partial<TCreate>,
  TFilters = Record<string, unknown>,
>(
  config: ResourceHooksConfig<TEntity, TCreate, TUpdate, TFilters>
): ResourceHooks<TEntity, TCreate, TUpdate, TFilters> {
  const {
    name,
    basePath: rawBasePath,
    keys,
    keyField = 'id',
    transformResponse = (d) => d as TEntity,
    transformRequest = (d) => d,
    staleTime = 5 * 60 * 1000,
    optimisticUpdates = true,
    updateMethod = 'patch',
    defaultPageSize = 20,
    reconcileDelayMs = DEFAULT_RECONCILE_DELAY_MS,
    matchesListFilter,
    listInsertComparator,
  } = config;

  // Strip leading slash from basePath for Ky prefixUrl compatibility
  // Ky's prefixUrl requires paths without leading slashes
  const basePath = rawBasePath.startsWith('/') ? rawBasePath.slice(1) : rawBasePath;

  // Query Hooks

  const useList = (filters?: TFilters, readOptions?: ResourceReadOptions<TEntity[]>) => {
    const { expectedStatuses, ...options } = readOptions ?? {};
    return useQuery<TEntity[], ApiError>({
      queryKey: keys.list(filters ?? ({} as TFilters)),
      // `signal` lets React Query abort a superseded request (a filter or sort
      // that changed while the previous response was in flight) instead of letting
      // it complete and populate a key nobody observes any more.
      queryFn: async ({ signal }) => {
        const params = buildSearchParams(filters as Record<string, unknown> | undefined);
        const url = params ? `${basePath}?${params}` : basePath;
        const response = await api.get<ApiItemsResponse<unknown>>(url, {
          signal,
          expectedStatuses,
        });
        return response.data.items.map(transformResponse);
      },
      staleTime,
      ...options,
    });
  };

  const useInfiniteList = (
    filters?: TFilters,
    options?: Omit<
      UseInfiniteQueryOptions<ApiListResponse<TEntity>, ApiError>,
      'queryKey' | 'queryFn' | 'getNextPageParam' | 'initialPageParam'
    > & { pageSize?: number }
  ) => {
    const pageSize = options?.pageSize ?? defaultPageSize;

    return useInfiniteQuery<
      ApiListResponse<TEntity>,
      ApiError,
      InfiniteData<ApiListResponse<TEntity>>,
      readonly unknown[],
      string | undefined
    >({
      queryKey: [...keys.list(filters ?? ({} as TFilters)), 'infinite'] as const,
      queryFn: async ({ pageParam, signal }) => {
        const params = new URLSearchParams();
        params.set('pageSize', String(pageSize));
        if (pageParam) params.set('cursor', pageParam);
        if (filters) {
          appendFiltersToParams(params, filters as Record<string, unknown>);
        }
        const response = await api.get<ApiListResponse<unknown>>(`${basePath}?${params}`, {
          signal,
        });
        return {
          data: {
            items: response.data.items.map(transformResponse),
            pagination: response.data.pagination,
          },
        };
      },
      getNextPageParam: (lastPage) =>
        lastPage.data.pagination.hasMore
          ? (lastPage.data.pagination.nextCursor ?? undefined)
          : undefined,
      initialPageParam: undefined as string | undefined,
      staleTime: typeof staleTime === 'number' ? staleTime : undefined,
      ...options,
    } as Parameters<
      typeof useInfiniteQuery<
        ApiListResponse<TEntity>,
        ApiError,
        InfiniteData<ApiListResponse<TEntity>>,
        readonly unknown[],
        string | undefined
      >
    >[0]);
  };

  const useDetail = (id: string | null | undefined, readOptions?: ResourceReadOptions<TEntity>) => {
    const { expectedStatuses, ...options } = readOptions ?? {};
    return useQuery<TEntity, ApiError>({
      queryKey: keys.detail(id!),
      queryFn: async ({ signal }) => {
        const response = await api.get<ApiResponse<unknown>>(`${basePath}/${id}`, {
          signal,
          expectedStatuses,
        });
        return transformResponse(response.data);
      },
      enabled: !!id,
      staleTime,
      ...options,
    });
  };

  // Mutation Hooks

  const useCreate = (options?: UseMutationOptions<TEntity, ApiError, TCreate>) => {
    const queryClient = useQueryClient();

    // Extract consumer callbacks before spreading to prevent override
    const {
      onSuccess: consumerOnSuccess,
      onError: consumerOnError,
      ...restOptions
    } = options ?? {};

    return useMutation<TEntity, ApiError, TCreate>({
      ...restOptions,
      mutationFn: async (data: TCreate) => {
        try {
          const response = await api.post<ApiResponse<unknown>>(basePath, transformRequest(data));
          return transformResponse(response.data);
        } catch (error) {
          throw ApiError.fromUnknown(error);
        }
      },
      onSuccess: async (...args) => {
        const [newEntity] = args;
        const entityId = getEntityKey(newEntity, keyField);

        // Cache the authoritative entity for its detail query.
        if (entityId) {
          queryClient.setQueryData(keys.detail(entityId), newEntity);
        }

        if (optimisticUpdates) {
          // Read-your-writes: insert the authoritative entity into list caches
          // NOW, then reconcile with the server AFTER the projection SLA.
          // Invalidating immediately would refetch the lagging read store and
          // make the just-created row missing for ~1-2s.
          await queryClient.cancelQueries({ queryKey: keys.lists() });
          insertEntityIntoLists<TEntity, TFilters>(queryClient, keys.lists(), newEntity, {
            keyField,
            matchesFilter: matchesListFilter,
            comparator: listInsertComparator,
          });
          scheduleListReconcile(queryClient, keys.lists(), reconcileDelayMs);
        } else {
          await queryClient.invalidateQueries({ queryKey: keys.lists() });
        }

        logger.info(`[${name}] Created`, { id: entityId });
        // Forward to consumer
        consumerOnSuccess?.(...args);
      },
      onError: (...args) => {
        const [error] = args;
        logger.error(`[${name}] Create failed`, {
          code: error.code,
          message: error.message,
          correlationId: error.correlationId,
        });
        consumerOnError?.(...args);
      },
    });
  };

  const useUpdate = (
    options?: UseMutationOptions<
      TEntity,
      ApiError,
      { id: string; data: TUpdate },
      OptimisticContext<TEntity>
    >
  ) => {
    const queryClient = useQueryClient();

    // Create optimistic update handler if enabled
    const handleOptimisticUpdate:
      | ((variables: { id: string; data: TUpdate }) => Promise<OptimisticContext<TEntity>>)
      | undefined = optimisticUpdates
      ? async ({
          id,
          data,
        }: {
          id: string;
          data: TUpdate;
        }): Promise<OptimisticContext<TEntity>> => {
          // Cancel in-flight detail + list queries so they can't clobber the
          // optimistic state before the request settles.
          await queryClient.cancelQueries({ queryKey: keys.detail(id) });
          await queryClient.cancelQueries({ queryKey: keys.lists() });

          // Snapshot previous values for rollback.
          const previous = queryClient.getQueryData<TEntity>(keys.detail(id));
          const previousLists = snapshotLists(queryClient, keys.lists());

          const patch = {
            ...(data as Partial<TEntity>),
            updatedAt: new Date().toISOString(),
          } as Partial<TEntity>;

          // Optimistic update of the detail cache.
          if (previous) {
            queryClient.setQueryData<TEntity>(keys.detail(id), {
              ...previous,
              ...patch,
            } as TEntity);
          }

          // Optimistic in-place patch of matching list rows (both cache shapes)
          // for instant read-your-writes edit reflection.
          patchEntityInLists<TEntity>(queryClient, keys.lists(), id, patch, keyField);

          return { previous, previousLists };
        }
      : undefined;

    const {
      onSuccess: consumerOnSuccess,
      onError: consumerOnError,
      ...restUpdateOptions
    } = options ?? {};

    return useMutation<
      TEntity,
      ApiError,
      { id: string; data: TUpdate },
      OptimisticContext<TEntity>
    >({
      ...restUpdateOptions,
      mutationFn: async ({ id, data }) => {
        try {
          const response = await api[updateMethod]<ApiResponse<unknown>>(
            `${basePath}/${id}`,
            transformRequest(data)
          );
          return transformResponse(response.data);
        } catch (error) {
          throw ApiError.fromUnknown(error);
        }
      },
      onMutate: handleOptimisticUpdate,
      onError: (...args) => {
        const [error, variables, context] = args;
        // Rollback on error
        if (optimisticUpdates) {
          if (context?.previous) {
            queryClient.setQueryData(keys.detail(variables.id), context.previous);
          }
          restoreLists(queryClient, context?.previousLists);
        }
        logger.error(`[${name}] Update failed`, {
          id: variables.id,
          code: error.code,
          message: error.message,
          correlationId: error.correlationId,
        });
        consumerOnError?.(...args);
      },
      onSuccess: (...args) => {
        const [updated, variables] = args;
        // Update detail cache with the authoritative server response.
        queryClient.setQueryData(keys.detail(variables.id), updated);

        if (optimisticUpdates) {
          // Replace matching list rows with the authoritative entity, then
          // reconcile after the projection SLA (an immediate invalidate would
          // refetch stale read-store data and briefly revert the edit).
          patchEntityInLists<TEntity>(
            queryClient,
            keys.lists(),
            variables.id,
            () => updated,
            keyField
          );
          scheduleListReconcile(queryClient, keys.lists(), reconcileDelayMs);
        } else {
          queryClient.invalidateQueries({ queryKey: keys.lists() });
        }
        logger.info(`[${name}] Updated`, { id: variables.id });
        consumerOnSuccess?.(...args);
      },
    });
  };

  const useDelete = (
    options?: UseMutationOptions<void, ApiError, string, OptimisticContext<TEntity>>
  ) => {
    const queryClient = useQueryClient();

    // Create optimistic delete handler if enabled
    const handleOptimisticDelete:
      ((id: string) => Promise<OptimisticContext<TEntity>>) | undefined = optimisticUpdates
      ? async (id: string): Promise<OptimisticContext<TEntity>> => {
          // Cancel in-flight list queries
          await queryClient.cancelQueries({ queryKey: keys.lists() });

          // Snapshot list data for rollback (shape-agnostic).
          const previousLists = snapshotLists(queryClient, keys.lists());

          // Optimistic remove from lists across BOTH cache shapes
          // (flat array + InfiniteData) and all pages.
          removeEntityFromLists<TEntity>(queryClient, keys.lists(), id, keyField);

          return { previousLists };
        }
      : undefined;

    const {
      onSuccess: consumerOnSuccess,
      onError: consumerOnError,
      ...restDeleteOptions
    } = options ?? {};

    return useMutation<void, ApiError, string, OptimisticContext<TEntity>>({
      ...restDeleteOptions,
      mutationFn: async (id: string) => {
        try {
          await api.delete(`${basePath}/${id}`);
        } catch (error) {
          throw ApiError.fromUnknown(error);
        }
      },
      onMutate: handleOptimisticDelete,
      onError: (...args) => {
        const [, id, context] = args;
        // Rollback on error
        if (optimisticUpdates) {
          restoreLists(queryClient, context?.previousLists);
        }
        logger.error(`[${name}] Delete failed`, {
          id,
          code: args[0].code,
          message: args[0].message,
          correlationId: args[0].correlationId,
        });
        consumerOnError?.(...args);
      },
      onSuccess: (...args) => {
        const [, id] = args;
        // Remove from detail cache
        queryClient.removeQueries({ queryKey: keys.detail(id) });
        if (optimisticUpdates) {
          // The row is already gone from the list cache (optimistic remove).
          // Reconcile after the projection SLA — an immediate invalidate would
          // refetch the lagging read store and make the deleted row reappear.
          scheduleListReconcile(queryClient, keys.lists(), reconcileDelayMs);
        } else {
          queryClient.invalidateQueries({ queryKey: keys.lists() });
        }
        logger.info(`[${name}] Deleted`, { id });
        consumerOnSuccess?.(...args);
      },
    });
  };

  // Utility Functions

  const prefetchDetail = async (queryClient: QueryClient, id: string) => {
    await queryClient.prefetchQuery({
      queryKey: keys.detail(id),
      queryFn: async ({ signal }) => {
        const response = await api.get<ApiResponse<unknown>>(`${basePath}/${id}`, { signal });
        return transformResponse(response.data);
      },
      staleTime,
    });
  };

  const invalidateAll = async (queryClient: QueryClient) => {
    await queryClient.invalidateQueries({ queryKey: keys.all });
  };

  const invalidateLists = async (queryClient: QueryClient) => {
    await queryClient.invalidateQueries({ queryKey: keys.lists() });
  };

  const setDetailData = (queryClient: QueryClient, id: string, data: TEntity) => {
    queryClient.setQueryData(keys.detail(id), data);
  };

  // Return All Hooks

  return {
    useList,
    useInfiniteList,
    useDetail,
    useCreate,
    useUpdate,
    useDelete,
    prefetchDetail,
    invalidateAll,
    invalidateLists,
    setDetailData,
    keys,
  };
}

// Helper Functions

/**
 * Build URLSearchParams from filter object
 */
function buildSearchParams(filters?: Record<string, unknown>): string {
  if (!filters) return '';

  const params = new URLSearchParams();
  appendFiltersToParams(params, filters);
  return params.toString();
}

/**
 * Append filter values to URLSearchParams
 */
function appendFiltersToParams(params: URLSearchParams, filters: Record<string, unknown>): void {
  Object.entries(filters).forEach(([key, value]) => {
    if (value === undefined || value === null || value === '') return;

    if (Array.isArray(value)) {
      value.forEach((v) => params.append(key, String(v)));
    } else if (typeof value === 'object') {
      params.set(key, JSON.stringify(value));
    } else {
      params.set(key, String(value));
    }
  });
}
