/**
 * Nested Resource Hooks Factory
 *
 * Creates React Query hooks for nested sub-resources with parent context.
 * Handles resources like:
 * - /v1/chats/{sessionId}/messages
 * - /v1/agents/{agentId}/policy
 * - /v1/pipelines/{pipelineId}/versions
 *
 * Features:
 * - Hierarchical query keys with parent context
 * - Cascade invalidation (parent change invalidates nested)
 * - Path template resolution with parent parameters
 * - Complex filter building
 * - Optimistic updates with parent awareness
 *
 * @example
 * ```ts
 * // Define hooks for chat messages (nested under sessions)
 * const messageHooks = createNestedResourceHooks<Message, CreateMessage, UpdateMessage>({
 *   name: 'Message',
 *   parentPath: 'chats',
 *   resourcePath: 'messages',
 *   keys: messageKeys,
 * });
 *
 * // Use in components
 * function ChatMessages({ sessionId }: { sessionId: string }) {
 *   const { data: messages } = messageHooks.useList(sessionId, { status: 'unread' });
 *   const createMessage = messageHooks.useCreate(sessionId);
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
  BaseEntity,
  OptimisticContext,
} from './types';
import type { PathTemplate, ComplexFilters } from './types';
import { resolvePath } from './pathTemplates';
import { buildComplexFilters } from './filterBuilder';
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

// Type Definitions

/**
 * Query key factory for nested resources with parent context
 */
export interface NestedQueryKeyFactory<TFilters = Record<string, unknown>> {
  /** All keys for a parent: ['resource', 'nested', parentId] */
  all: (parentId: string) => readonly unknown[];
  /** List keys for a parent: ['resource', 'nested', parentId, 'list'] */
  lists: (parentId: string) => readonly unknown[];
  /** Specific list with filters: ['resource', 'nested', parentId, 'list', filters] */
  list: (parentId: string, filters: TFilters) => readonly unknown[];
  /** Detail keys for a parent: ['resource', 'nested', parentId, 'detail'] */
  details: (parentId: string) => readonly unknown[];
  /** Specific detail: ['resource', 'nested', parentId, 'detail', id] */
  detail: (parentId: string, id: string) => readonly unknown[];
}

/**
 * Configuration for nested resource hooks
 */
export interface NestedResourceConfig<
  TEntity extends BaseEntity,
  TCreate = Omit<TEntity, keyof BaseEntity>,
  TUpdate = Partial<TCreate>,
  TFilters = Record<string, unknown>,
> {
  /** Resource name for logging (e.g., "Message") */
  name: string;

  /** Parent path (e.g., "chats" or "{orgId}/teams") */
  parentPath: string | PathTemplate;

  /** Resource path (e.g., "messages") */
  resourcePath: string;

  /** Query key factory for nested resources */
  keys: NestedQueryKeyFactory<TFilters>;

  /** Transform API response to entity (optional) */
  transformResponse?: (data: unknown) => TEntity;

  /** Transform entity to API request (optional) */
  transformRequest?: (data: TCreate | TUpdate) => unknown;

  /** Default stale time in ms (default: 5 minutes) */
  staleTime?: number;

  /** Enable optimistic updates for mutations (default: true) */
  optimisticUpdates?: boolean;

  /** Default page size for list queries (default: 20) */
  defaultPageSize?: number;

  /** Descriptive ID field name for cache key resolution (default: 'id') */
  keyField?: string;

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
   * filtered/sorted view. Defaults to a shallow filter-equality heuristic.
   */
  matchesListFilter?: (entity: TEntity, filters: TFilters) => boolean;

  /**
   * Comparator used to position an optimistically-inserted row within the
   * first page / flat list. Omit to prepend (top), correct for recency-sorted
   * lists. Return `< 0` when `a` should sort before `b`.
   */
  listInsertComparator?: (a: TEntity, b: TEntity, filters: TFilters) => number;
}

/**
 * Return type for nested resource hooks
 */
export interface NestedResourceHooks<TEntity extends BaseEntity, TCreate, TUpdate, TFilters> {
  // Query Hooks

  /**
   * Fetch a list of nested entities with optional filters
   */
  useList: (
    parentId: string | null | undefined,
    filters?: TFilters,
    options?: Omit<UseQueryOptions<TEntity[], ApiError>, 'queryKey' | 'queryFn'>
  ) => ReturnType<typeof useQuery<TEntity[], ApiError>>;

  /**
   * Fetch an infinite list with cursor-based pagination
   */
  useInfiniteList: (
    parentId: string | null | undefined,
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
   * Fetch a single nested entity by ID
   */
  useDetail: (
    parentId: string | null | undefined,
    id: string | null | undefined,
    options?: Omit<UseQueryOptions<TEntity, ApiError>, 'queryKey' | 'queryFn'>
  ) => ReturnType<typeof useQuery<TEntity, ApiError>>;

  // Mutation Hooks

  /**
   * Create a new nested entity
   */
  useCreate: (
    parentId: string | null | undefined,
    options?: UseMutationOptions<TEntity, ApiError, TCreate>
  ) => ReturnType<typeof useMutation<TEntity, ApiError, TCreate>>;

  /**
   * Update an existing nested entity
   */
  useUpdate: (
    parentId: string | null | undefined,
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
   * Delete a nested entity
   */
  useDelete: (
    parentId: string | null | undefined,
    options?: UseMutationOptions<void, ApiError, string, OptimisticContext<TEntity>>
  ) => ReturnType<typeof useMutation<void, ApiError, string, OptimisticContext<TEntity>>>;

  // Utility Functions

  /**
   * Prefetch a detail query
   */
  prefetchDetail: (queryClient: QueryClient, parentId: string, id: string) => Promise<void>;

  /**
   * Invalidate all queries for a specific parent
   */
  invalidateAll: (queryClient: QueryClient, parentId: string) => Promise<void>;

  /**
   * Set detail data in cache (useful after mutations)
   */
  setDetailData: (queryClient: QueryClient, parentId: string, id: string, data: TEntity) => void;

  /**
   * Get query keys for external use
   */
  keys: NestedQueryKeyFactory<TFilters>;
}

// Factory Implementation

/**
 * Creates a complete set of React Query hooks for a nested resource.
 *
 * Nested resources are sub-resources that exist under a parent resource,
 * such as messages under a chat session or versions under a pipeline.
 *
 * @param config - Configuration for the nested resource
 * @returns Object containing all CRUD hooks and utilities
 *
 * @example
 * ```ts
 * // Define nested resource hooks
 * const messageHooks = createNestedResourceHooks<Message, CreateMessage, UpdateMessage>({
 *   name: 'Message',
 *   parentPath: 'chats',
 *   resourcePath: 'messages',
 *   keys: {
 *     all: (parentId) => ['chats', 'messages', parentId],
 *     lists: (parentId) => ['chats', 'messages', parentId, 'list'],
 *     list: (parentId, filters) => ['chats', 'messages', parentId, 'list', filters],
 *     details: (parentId) => ['chats', 'messages', parentId, 'detail'],
 *     detail: (parentId, id) => ['chats', 'messages', parentId, 'detail', id],
 *   },
 * });
 *
 * // Use in components
 * function ChatMessages({ sessionId }: { sessionId: string }) {
 *   const { data } = messageHooks.useList(sessionId, { status: 'unread' });
 *   const createMessage = messageHooks.useCreate(sessionId);
 *
 *   const handleSend = () => {
 *     createMessage.mutate({ content: 'Hello!' });
 *   };
 *
 *   return <div>{data?.map(msg => <Message key={msg.id} {...msg} />)}</div>;
 * }
 * ```
 */
export function createNestedResourceHooks<
  TEntity extends BaseEntity,
  TCreate = Omit<TEntity, keyof BaseEntity>,
  TUpdate = Partial<TCreate>,
  TFilters = Record<string, unknown>,
>(
  config: NestedResourceConfig<TEntity, TCreate, TUpdate, TFilters>
): NestedResourceHooks<TEntity, TCreate, TUpdate, TFilters> {
  const {
    name,
    parentPath,
    resourcePath,
    keys,
    transformResponse = (d) => d as TEntity,
    transformRequest = (d) => d,
    staleTime = 5 * 60 * 1000,
    optimisticUpdates = true,
    defaultPageSize = 20,
    keyField = 'id',
    reconcileDelayMs = DEFAULT_RECONCILE_DELAY_MS,
    matchesListFilter,
    listInsertComparator,
  } = config;

  // Helper Functions

  /**
   * Build the full path for a nested resource
   *
   * @param parentId - Parent resource ID
   * @param resourceId - Optional resource ID for detail operations
   * @returns Resolved path
   */
  function buildPath(parentId: string, resourceId?: string): string {
    // Resolve parent path if it's a template
    let resolvedParent: string;
    if (typeof parentPath === 'function') {
      resolvedParent = resolvePath(parentPath, { parentId });
    } else if (typeof parentPath === 'string' && parentPath.includes('{')) {
      resolvedParent = resolvePath(parentPath, { parentId });
    } else {
      resolvedParent = String(parentPath);
    }

    // Remove leading/trailing slashes
    resolvedParent = resolvedParent.replace(/^\/+|\/+$/g, '');
    const resolvedResource = resourcePath.replace(/^\/+|\/+$/g, '');

    // Build full path
    const parts = [resolvedParent, parentId, resolvedResource];
    if (resourceId) {
      parts.push(resourceId);
    }

    return parts.join('/');
  }

  /**
   * Validate that parentId is provided
   */
  function validateParentId(parentId: string | null | undefined): void {
    if (!parentId) {
      throw new Error(
        `[${name}] parentId is required for nested resource operations. ` +
          `Ensure you provide a valid parent ID.`
      );
    }
  }

  // Query Hooks

  const useList = (
    parentId: string | null | undefined,
    filters?: TFilters,
    options?: Omit<UseQueryOptions<TEntity[], ApiError>, 'queryKey' | 'queryFn'>
  ) => {
    return useQuery<TEntity[], ApiError>({
      queryKey: keys.list(parentId ?? '', filters ?? ({} as TFilters)),
      queryFn: async () => {
        validateParentId(parentId);

        const path = buildPath(parentId!);
        const filterParams = filters
          ? buildComplexFilters(filters as ComplexFilters).toString()
          : '';
        const url = filterParams ? `${path}?${filterParams}` : path;

        const response = await api.get<ApiItemsResponse<unknown>>(url);
        return response.data.items.map(transformResponse);
      },
      enabled: !!parentId && options?.enabled !== false,
      staleTime,
      ...options,
    });
  };

  const useInfiniteList = (
    parentId: string | null | undefined,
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
      queryKey: [...keys.list(parentId ?? '', filters ?? ({} as TFilters)), 'infinite'] as const,
      queryFn: async ({ pageParam }) => {
        validateParentId(parentId);

        const path = buildPath(parentId!);
        const params = new URLSearchParams();
        params.set('pageSize', String(pageSize));
        if (pageParam) params.set('cursor', pageParam);

        if (filters) {
          const filterParams = buildComplexFilters(filters as ComplexFilters);
          filterParams.forEach((value, key) => {
            params.set(key, value);
          });
        }

        const response = await api.get<ApiListResponse<unknown>>(`${path}?${params}`);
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
      enabled: !!parentId && options?.enabled !== false,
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

  const useDetail = (
    parentId: string | null | undefined,
    id: string | null | undefined,
    options?: Omit<UseQueryOptions<TEntity, ApiError>, 'queryKey' | 'queryFn'>
  ) => {
    return useQuery<TEntity, ApiError>({
      queryKey: keys.detail(parentId ?? '', id ?? ''),
      queryFn: async () => {
        validateParentId(parentId);
        if (!id) {
          throw new Error(`[${name}] id is required for detail query`);
        }

        const path = buildPath(parentId!, id);
        const response = await api.get<ApiResponse<unknown>>(path);
        return transformResponse(response.data);
      },
      enabled: !!parentId && !!id && options?.enabled !== false,
      staleTime,
      ...options,
    });
  };

  // Mutation Hooks

  const useCreate = (
    parentId: string | null | undefined,
    options?: UseMutationOptions<TEntity, ApiError, TCreate>
  ) => {
    const queryClient = useQueryClient();

    // Extract consumer callbacks so factory logic always runs and is not
    // overridden by a consumer-provided onSuccess/onError.
    const {
      onSuccess: consumerOnSuccess,
      onError: consumerOnError,
      ...restOptions
    } = options ?? {};

    return useMutation<TEntity, ApiError, TCreate>({
      ...restOptions,
      mutationFn: async (data: TCreate) => {
        validateParentId(parentId);

        const path = buildPath(parentId!);
        const response = await api.post<ApiResponse<unknown>>(path, transformRequest(data));
        return transformResponse(response.data);
      },
      onSuccess: async (...args) => {
        const [newEntity] = args;
        if (!parentId) {
          consumerOnSuccess?.(...args);
          return;
        }

        const listsKey = keys.lists(parentId);
        const entityId = getEntityKey(newEntity, keyField);
        if (entityId) {
          queryClient.setQueryData(keys.detail(parentId, entityId), newEntity);
        }

        if (optimisticUpdates) {
          // Read-your-writes: insert the authoritative entity into list caches
          // now, then reconcile after the projection SLA.
          await queryClient.cancelQueries({ queryKey: listsKey });
          insertEntityIntoLists<TEntity, TFilters>(queryClient, listsKey, newEntity, {
            keyField,
            matchesFilter: matchesListFilter,
            comparator: listInsertComparator,
          });
          scheduleListReconcile(queryClient, listsKey, reconcileDelayMs);
        } else {
          await queryClient.invalidateQueries({ queryKey: listsKey });
        }

        logger.info(`[${name}] Created`, { parentId, id: entityId });
        consumerOnSuccess?.(...args);
      },
      onError: (...args) => {
        const [error] = args;
        logger.error(`[${name}] Create failed`, {
          parentId,
          code: error.code,
          message: error.message,
          correlationId: error.correlationId,
        });
        consumerOnError?.(...args);
      },
    });
  };

  const useUpdate = (
    parentId: string | null | undefined,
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
          if (!parentId) return {};

          const listsKey = keys.lists(parentId);

          // Cancel in-flight detail + list queries.
          await queryClient.cancelQueries({ queryKey: keys.detail(parentId, id) });
          await queryClient.cancelQueries({ queryKey: listsKey });

          // Snapshot previous values for rollback.
          const previous = queryClient.getQueryData<TEntity>(keys.detail(parentId, id));
          const previousLists = snapshotLists(queryClient, listsKey);

          const patch = {
            ...(data as Partial<TEntity>),
            updatedAt: new Date().toISOString(),
          } as Partial<TEntity>;

          // Optimistic update of the detail cache.
          if (previous) {
            queryClient.setQueryData<TEntity>(keys.detail(parentId, id), {
              ...previous,
              ...patch,
            } as TEntity);
          }

          // Optimistic in-place patch of matching list rows (both cache shapes).
          patchEntityInLists<TEntity>(queryClient, listsKey, id, patch, keyField);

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
        validateParentId(parentId);

        const path = buildPath(parentId!, id);
        const response = await api.patch<ApiResponse<unknown>>(path, transformRequest(data));
        return transformResponse(response.data);
      },
      onMutate: handleOptimisticUpdate,
      onError: (...args) => {
        const [error, variables, context] = args;
        if (parentId) {
          // Rollback on error
          if (optimisticUpdates) {
            if (context?.previous) {
              queryClient.setQueryData(keys.detail(parentId, variables.id), context.previous);
            }
            restoreLists(queryClient, context?.previousLists);
          }
          logger.error(`[${name}] Update failed`, {
            parentId,
            id: variables.id,
            code: error.code,
            message: error.message,
            correlationId: error.correlationId,
          });
        }
        consumerOnError?.(...args);
      },
      onSuccess: (...args) => {
        const [updated, variables] = args;
        if (parentId) {
          const listsKey = keys.lists(parentId);
          // Update detail cache with the authoritative server response.
          queryClient.setQueryData(keys.detail(parentId, variables.id), updated);

          if (optimisticUpdates) {
            patchEntityInLists<TEntity>(
              queryClient,
              listsKey,
              variables.id,
              () => updated,
              keyField
            );
            scheduleListReconcile(queryClient, listsKey, reconcileDelayMs);
          } else {
            queryClient.invalidateQueries({ queryKey: listsKey });
          }
          logger.info(`[${name}] Updated`, { parentId, id: variables.id });
        }
        consumerOnSuccess?.(...args);
      },
    });
  };

  const useDelete = (
    parentId: string | null | undefined,
    options?: UseMutationOptions<void, ApiError, string, OptimisticContext<TEntity>>
  ) => {
    const queryClient = useQueryClient();

    // Create optimistic delete handler if enabled
    const handleOptimisticDelete:
      ((id: string) => Promise<OptimisticContext<TEntity>>) | undefined = optimisticUpdates
      ? async (id: string): Promise<OptimisticContext<TEntity>> => {
          if (!parentId) return {};

          const listsKey = keys.lists(parentId);

          // Cancel in-flight list queries
          await queryClient.cancelQueries({ queryKey: listsKey });

          // Snapshot list data for rollback (shape-agnostic).
          const previousLists = snapshotLists(queryClient, listsKey);

          // Optimistic remove from lists across BOTH cache shapes and all pages.
          removeEntityFromLists<TEntity>(queryClient, listsKey, id, keyField);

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
        validateParentId(parentId);

        const path = buildPath(parentId!, id);
        await api.delete(path);
      },
      onMutate: handleOptimisticDelete,
      onError: (...args) => {
        const [error, id, context] = args;
        if (parentId) {
          // Rollback on error
          if (optimisticUpdates) {
            restoreLists(queryClient, context?.previousLists);
          }
          logger.error(`[${name}] Delete failed`, {
            parentId,
            id,
            code: error.code,
            message: error.message,
            correlationId: error.correlationId,
          });
        }
        consumerOnError?.(...args);
      },
      onSuccess: (...args) => {
        const [, id] = args;
        if (parentId) {
          const listsKey = keys.lists(parentId);
          // Remove from detail cache
          queryClient.removeQueries({ queryKey: keys.detail(parentId, id) });

          if (optimisticUpdates) {
            // Row already removed optimistically; reconcile after the
            // projection SLA so the deleted row does not reappear.
            scheduleListReconcile(queryClient, listsKey, reconcileDelayMs);
          } else {
            queryClient.invalidateQueries({ queryKey: listsKey });
          }
          logger.info(`[${name}] Deleted`, { parentId, id });
        }
        consumerOnSuccess?.(...args);
      },
    });
  };

  // Utility Functions

  const prefetchDetail = async (queryClient: QueryClient, parentId: string, id: string) => {
    validateParentId(parentId);

    await queryClient.prefetchQuery({
      queryKey: keys.detail(parentId, id),
      queryFn: async () => {
        const path = buildPath(parentId, id);
        const response = await api.get<ApiResponse<unknown>>(path);
        return transformResponse(response.data);
      },
      staleTime,
    });
  };

  const invalidateAll = async (queryClient: QueryClient, parentId: string) => {
    validateParentId(parentId);
    await queryClient.invalidateQueries({ queryKey: keys.all(parentId) });
  };

  const setDetailData = (queryClient: QueryClient, parentId: string, id: string, data: TEntity) => {
    validateParentId(parentId);
    queryClient.setQueryData(keys.detail(parentId, id), data);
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
    setDetailData,
    keys,
  };
}

// Helper Functions

/**
 * Create a nested query key factory
 *
 * Generates hierarchical query keys for nested resources that support
 * cascade invalidation from parent to children.
 *
 * @param resourceName - Name of the resource (e.g., "messages")
 * @param parentResourceName - Name of the parent resource (e.g., "chats")
 * @returns Nested query key factory
 *
 * @example
 * ```ts
 * const messageKeys = createNestedQueryKeys('messages', 'chats');
 * messageKeys.all('sess-123') // ['chats', 'messages', 'sess-123']
 * messageKeys.list('sess-123', { status: 'unread' }) // ['chats', 'messages', 'sess-123', 'list', {...}]
 * messageKeys.detail('sess-123', 'msg-456') // ['chats', 'messages', 'sess-123', 'detail', 'msg-456']
 * ```
 */
export function createNestedQueryKeys<TFilters = Record<string, unknown>>(
  resourceName: string,
  parentResourceName: string
): NestedQueryKeyFactory<TFilters> {
  return {
    all: (parentId: string) => [parentResourceName, resourceName, parentId] as const,
    lists: (parentId: string) => [parentResourceName, resourceName, parentId, 'list'] as const,
    list: (parentId: string, filters: TFilters) =>
      [parentResourceName, resourceName, parentId, 'list', filters] as const,
    details: (parentId: string) => [parentResourceName, resourceName, parentId, 'detail'] as const,
    detail: (parentId: string, id: string) =>
      [parentResourceName, resourceName, parentId, 'detail', id] as const,
  };
}
