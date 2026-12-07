/**
 * Batch Operations Factory
 *
 * Creates mutation hooks for batch endpoints with support for:
 * - Batch create (POST /batch)
 * - Batch update (PATCH /batch)
 * - Batch delete (DELETE /batch)
 * - Partial success handling (some succeed, some fail)
 * - Detailed failure information per item
 * - Cascade query invalidation
 *
 * @example
 * ```ts
 * // Create batch operation hooks for assets
 * const assetBatchOps = createBatchOperation<Asset, CreateAssetInput, UpdateAssetInput>({
 *   name: 'Asset',
 *   basePath: '/v1/assets',
 *   keys: assetKeys,
 * });
 *
 * // Use in a component
 * function BulkAssetActions() {
 *   const batchCreate = assetBatchOps.useBatchCreate();
 *   const batchUpdate = assetBatchOps.useBatchUpdate();
 *   const batchDelete = assetBatchOps.useBatchDelete();
 *
 *   const handleBulkCreate = () => {
 *     batchCreate.mutate({
 *       items: [
 *         { name: 'Asset 1', type: 'video' },
 *         { name: 'Asset 2', type: 'image' }
 *       ]
 *     });
 *   };
 *
 *   const handleBulkUpdate = () => {
 *     batchUpdate.mutate({
 *       items: [
 *         { id: '1', name: 'Updated Asset 1' },
 *         { id: '2', name: 'Updated Asset 2' }
 *       ]
 *     });
 *   };
 *
 *   const handleBulkDelete = () => {
 *     batchDelete.mutate({ ids: ['1', '2', '3'] });
 *   };
 *
 *   return (
 *     <div>
 *       <button onClick={handleBulkCreate}>Create Multiple</button>
 *       <button onClick={handleBulkUpdate}>Update Multiple</button>
 *       <button onClick={handleBulkDelete}>Delete Multiple</button>
 *     </div>
 *   );
 * }
 * ```
 */

import {
  useMutation,
  useQueryClient,
  type UseMutationOptions,
  type QueryClient,
} from '@tanstack/react-query';
import { api } from './apiClient';
import { ApiError } from './errors';
import type { QueryKeyFactory } from './types';
import { logger } from '@/utils/logger';

// Configuration Types

/**
 * Configuration for batch operations
 *
 * @template TEntity - Entity type
 * @template TCreate - Create input type
 * @template TUpdate - Update input type
 */
export interface BatchOperationConfig<TEntity, TCreate, TUpdate> {
  /** Resource name for logging (e.g., "Asset", "Collection") */
  name: string;

  /** Base API path (e.g., "/v1/assets") */
  basePath: string;

  /** Query key factory for cache invalidation */
  keys: QueryKeyFactory;

  /** Transform response data to entity */
  transformResponse?: (data: unknown) => TEntity;

  /** Transform create input before sending */
  transformRequest?: (data: TCreate | TUpdate) => unknown;
}

// Request/Response Types

/**
 * Batch create request
 */
export interface BatchCreateRequest<TCreate> {
  /** Items to create */
  items: TCreate[];
}

/**
 * Batch update request - items must include id
 */
export interface BatchUpdateRequest<TUpdate> {
  /** Items to update (each must have id) */
  items: Array<{ id: string } & TUpdate>;
}

/**
 * Batch delete request
 */
export interface BatchDeleteRequest {
  /** IDs to delete */
  ids: string[];
}

/**
 * Failure detail for a single item in a batch operation
 */
export interface FailureDetail {
  /** Index in the items array (for create/update) */
  index?: number;

  /** Entity ID (for update/delete) */
  id?: string;

  /** The item that failed (for debugging) */
  item?: unknown;

  /** Error information */
  error: {
    code: string;
    message: string;
  };
}

/**
 * Batch create response
 */
export interface BatchCreateResponse<TEntity> {
  /** Successfully created entities */
  created: TEntity[];

  /** Failed items */
  failed: FailureDetail[];

  /** Summary statistics */
  summary: {
    total: number;
    successful: number;
    failed: number;
  };
}

/**
 * Batch update response
 */
export interface BatchUpdateResponse<TEntity> {
  /** Successfully updated entities */
  updated: TEntity[];

  /** Failed items */
  failed: FailureDetail[];

  /** Summary statistics */
  summary: {
    total: number;
    successful: number;
    failed: number;
  };
}

/**
 * Batch delete response
 */
export interface BatchDeleteResponse {
  /** Successfully deleted IDs */
  deleted: string[];

  /** Failed items */
  failed: FailureDetail[];

  /** Summary statistics */
  summary: {
    total: number;
    successful: number;
    failed: number;
  };
}

// Hooks Return Type

/**
 * Return type from createBatchOperation factory
 */
export interface BatchOperationHooks<TEntity, TCreate, TUpdate> {
  /** Hook for batch create operations */
  useBatchCreate: (
    options?: UseMutationOptions<
      BatchCreateResponse<TEntity>,
      ApiError,
      BatchCreateRequest<TCreate>
    >
  ) => ReturnType<
    typeof useMutation<BatchCreateResponse<TEntity>, ApiError, BatchCreateRequest<TCreate>>
  >;

  /** Hook for batch update operations */
  useBatchUpdate: (
    options?: UseMutationOptions<
      BatchUpdateResponse<TEntity>,
      ApiError,
      BatchUpdateRequest<TUpdate>
    >
  ) => ReturnType<
    typeof useMutation<BatchUpdateResponse<TEntity>, ApiError, BatchUpdateRequest<TUpdate>>
  >;

  /** Hook for batch delete operations */
  useBatchDelete: (
    options?: UseMutationOptions<BatchDeleteResponse, ApiError, BatchDeleteRequest>
  ) => ReturnType<typeof useMutation<BatchDeleteResponse, ApiError, BatchDeleteRequest>>;
}

// Helper Functions

/**
 * Maximum number of items permitted in a single batch operation.
 */
export const MAX_BATCH_SIZE = 100;

/**
 * Assert that a batch does not exceed {@link MAX_BATCH_SIZE} items.
 *
 * @throws Error if `items.length` is greater than {@link MAX_BATCH_SIZE}.
 */
export function assertBatchSize(items: readonly unknown[]): void {
  if (items.length > MAX_BATCH_SIZE) {
    throw new Error(
      `Batch operations are limited to ${MAX_BATCH_SIZE} items (got ${items.length}).`
    );
  }
}

/**
 * Strip leading slash from path for Ky prefixUrl compatibility
 */
function normalizePath(path: string): string {
  return path.startsWith('/') ? path.slice(1) : path;
}

/**
 * Validate that items array is not empty
 */
function validateItemsArray(items: unknown[], operation: string, resourceName: string): void {
  if (!items || items.length === 0) {
    throw new Error(`[${resourceName}] ${operation}: items array cannot be empty`);
  }
}

/**
 * Validate that ids array is not empty
 */
function validateIdsArray(ids: string[], resourceName: string): void {
  if (!ids || ids.length === 0) {
    throw new Error(`[${resourceName}] Batch delete: ids array cannot be empty`);
  }
}

/**
 * Invalidate affected queries after batch operation
 */
function invalidateQueries(
  queryClient: QueryClient,
  keys: QueryKeyFactory,
  operation: 'create' | 'update' | 'delete',
  ids?: string[]
): void {
  // Always invalidate list queries
  queryClient.invalidateQueries({ queryKey: keys.lists() });

  // For update/delete, also invalidate specific detail queries
  if (operation !== 'create' && ids && ids.length > 0) {
    ids.forEach((id) => {
      queryClient.invalidateQueries({ queryKey: keys.detail(id) });
    });
  }
}

/**
 * Remove deleted items from cache
 */
function removeDeletedFromCache(
  queryClient: QueryClient,
  keys: QueryKeyFactory,
  deletedIds: string[]
): void {
  deletedIds.forEach((id) => {
    queryClient.removeQueries({ queryKey: keys.detail(id) });
  });
}

// Main Factory Function

/**
 * Create batch operation hooks for a resource
 *
 * Generates three mutation hooks:
 * - `useBatchCreate`: Create multiple entities
 * - `useBatchUpdate`: Update multiple entities
 * - `useBatchDelete`: Delete multiple entities
 *
 * All operations support partial success, returning both successful
 * and failed items with detailed error information.
 *
 * @template TEntity - Entity type
 * @template TCreate - Create input type
 * @template TUpdate - Update input type (defaults to Partial<TCreate>)
 * @param config - Batch operation configuration
 * @returns Object containing three mutation hook factories
 *
 * @example
 * ```ts
 * // Create hooks
 * const assetBatchOps = createBatchOperation<Asset, CreateAssetInput, UpdateAssetInput>({
 *   name: 'Asset',
 *   basePath: '/v1/assets',
 *   keys: assetKeys,
 *   transformResponse: (data) => data as Asset,
 * });
 *
 * // Use in component
 * function AssetBulkActions() {
 *   const batchCreate = assetBatchOps.useBatchCreate({
 *     onSuccess: (result) => {
 *       logger.info(`Created ${result.summary.successful} assets`);
 *       if (result.failed.length > 0) {
 *         logger.warn(`${result.summary.failed} failed`);
 *       }
 *     },
 *   });
 *
 *   return <button onClick={() => batchCreate.mutate({ items: [...] })}>
 *     Create Multiple
 *   </button>;
 * }
 * ```
 */
export function createBatchOperation<TEntity, TCreate, TUpdate = Partial<TCreate>>(
  config: BatchOperationConfig<TEntity, TCreate, TUpdate>
): BatchOperationHooks<TEntity, TCreate, TUpdate> {
  const {
    name,
    basePath,
    keys,
    transformResponse = (d) => d as TEntity,
    transformRequest,
  } = config;

  // Validate configuration
  if (!name || typeof name !== 'string') {
    throw new Error('[BatchOperation] Invalid name: must be a non-empty string');
  }

  if (!basePath || typeof basePath !== 'string') {
    throw new Error(`[${name}] Invalid basePath: must be a non-empty string`);
  }

  if (!keys) {
    throw new Error(`[${name}] Invalid keys: query key factory is required`);
  }

  const normalizedBasePath = normalizePath(basePath);
  const batchPath = `${normalizedBasePath}/batch`;

  // useBatchCreate Hook

  /**
   * Hook for batch create operations
   *
   * Creates multiple entities in a single request.
   * Supports partial success - some items may succeed while others fail.
   *
   * @example
   * ```ts
   * const batchCreate = useBatchCreate();
   *
   * batchCreate.mutate({
   *   items: [
   *     { name: 'Asset 1', type: 'video' },
   *     { name: 'Asset 2', type: 'image' }
   *   ]
   * });
   * ```
   */
  const useBatchCreate = (
    options?: UseMutationOptions<
      BatchCreateResponse<TEntity>,
      ApiError,
      BatchCreateRequest<TCreate>
    >
  ) => {
    const queryClient = useQueryClient();

    return useMutation<BatchCreateResponse<TEntity>, ApiError, BatchCreateRequest<TCreate>>({
      mutationFn: async (request: BatchCreateRequest<TCreate>) => {
        try {
          // Validate request
          validateItemsArray(request.items, 'Batch create', name);
          assertBatchSize(request.items);

          // Transform items if needed
          const transformedItems = transformRequest
            ? request.items.map((item) => transformRequest(item as TCreate))
            : request.items;

          // Make API request
          const response = await api.post<{
            data: {
              created: unknown[];
              failed: FailureDetail[];
              summary: { total: number; successful: number; failed: number };
            };
          }>(batchPath, { items: transformedItems });

          // Transform response
          const created = response.data.created.map(transformResponse);

          logger.info(`[${name}] Batch create completed`, {
            total: response.data.summary.total,
            successful: response.data.summary.successful,
            failed: response.data.summary.failed,
          });

          return {
            created,
            failed: response.data.failed,
            summary: response.data.summary,
          };
        } catch (error) {
          if (ApiError.isApiError(error)) {
            logger.error(`[${name}] Batch create failed`, {
              code: error.code,
              message: error.message,
              correlationId: error.correlationId,
            });
          } else {
            logger.error(`[${name}] Batch create failed with unexpected error`, {
              error: error instanceof Error ? error.message : String(error),
            });
          }
          throw error;
        }
      },

      onSuccess: () => {
        // Invalidate list queries
        invalidateQueries(queryClient, keys, 'create');

        logger.debug(`[${name}] Batch create: invalidated list queries`);
      },

      ...options,
    });
  };

  // useBatchUpdate Hook

  /**
   * Hook for batch update operations
   *
   * Updates multiple entities in a single request.
   * Each item must include an `id` field.
   * Supports partial success - some items may succeed while others fail.
   *
   * @example
   * ```ts
   * const batchUpdate = useBatchUpdate();
   *
   * batchUpdate.mutate({
   *   items: [
   *     { id: '1', name: 'Updated Name 1' },
   *     { id: '2', name: 'Updated Name 2' }
   *   ]
   * });
   * ```
   */
  const useBatchUpdate = (
    options?: UseMutationOptions<
      BatchUpdateResponse<TEntity>,
      ApiError,
      BatchUpdateRequest<TUpdate>
    >
  ) => {
    const queryClient = useQueryClient();

    return useMutation<BatchUpdateResponse<TEntity>, ApiError, BatchUpdateRequest<TUpdate>>({
      mutationFn: async (request: BatchUpdateRequest<TUpdate>) => {
        try {
          // Validate request
          validateItemsArray(request.items, 'Batch update', name);
          assertBatchSize(request.items);

          // Validate that all items have an id
          const missingIds = request.items.filter((item) => !item.id);
          if (missingIds.length > 0) {
            throw new Error(`[${name}] Batch update: all items must have an 'id' field`);
          }

          // Transform items if needed
          const transformedItems = transformRequest
            ? request.items.map((item) => transformRequest(item as unknown as TUpdate))
            : request.items;

          // Make API request
          const response = await api.patch<{
            data: {
              updated: unknown[];
              failed: FailureDetail[];
              summary: { total: number; successful: number; failed: number };
            };
          }>(batchPath, { items: transformedItems });

          // Transform response
          const updated = response.data.updated.map(transformResponse);

          logger.info(`[${name}] Batch update completed`, {
            total: response.data.summary.total,
            successful: response.data.summary.successful,
            failed: response.data.summary.failed,
          });

          return {
            updated,
            failed: response.data.failed,
            summary: response.data.summary,
          };
        } catch (error) {
          if (ApiError.isApiError(error)) {
            logger.error(`[${name}] Batch update failed`, {
              code: error.code,
              message: error.message,
              correlationId: error.correlationId,
            });
          } else {
            logger.error(`[${name}] Batch update failed with unexpected error`, {
              error: error instanceof Error ? error.message : String(error),
            });
          }
          throw error;
        }
      },

      onSuccess: (result) => {
        // Extract IDs of successfully updated items
        const updatedIds = result.updated
          .map((entity) => (entity as { id?: string }).id)
          .filter((id): id is string => !!id);

        // Invalidate affected queries
        invalidateQueries(queryClient, keys, 'update', updatedIds);

        logger.debug(`[${name}] Batch update: invalidated queries for ${updatedIds.length} items`);
      },

      ...options,
    });
  };

  // useBatchDelete Hook

  /**
   * Hook for batch delete operations
   *
   * Deletes multiple entities in a single request.
   * Supports partial success - some deletes may succeed while others fail.
   * Successfully deleted items are removed from the cache.
   *
   * @example
   * ```ts
   * const batchDelete = useBatchDelete();
   *
   * batchDelete.mutate({
   *   ids: ['1', '2', '3', '4']
   * });
   * ```
   */
  const useBatchDelete = (
    options?: UseMutationOptions<BatchDeleteResponse, ApiError, BatchDeleteRequest>
  ) => {
    const queryClient = useQueryClient();

    return useMutation<BatchDeleteResponse, ApiError, BatchDeleteRequest>({
      mutationFn: async (request: BatchDeleteRequest) => {
        try {
          // Validate request
          validateIdsArray(request.ids, name);
          assertBatchSize(request.ids);

          // Make API request (DELETE with body requires using raw client)
          const response = await api
            .raw()
            .delete(batchPath, {
              json: { ids: request.ids },
            })
            .json<{
              data: {
                deleted: string[];
                failed: FailureDetail[];
                summary: { total: number; successful: number; failed: number };
              };
            }>();

          logger.info(`[${name}] Batch delete completed`, {
            total: response.data.summary.total,
            successful: response.data.summary.successful,
            failed: response.data.summary.failed,
          });

          return {
            deleted: response.data.deleted,
            failed: response.data.failed,
            summary: response.data.summary,
          };
        } catch (error) {
          if (ApiError.isApiError(error)) {
            logger.error(`[${name}] Batch delete failed`, {
              code: error.code,
              message: error.message,
              correlationId: error.correlationId,
            });
          } else {
            logger.error(`[${name}] Batch delete failed with unexpected error`, {
              error: error instanceof Error ? error.message : String(error),
            });
          }
          throw error;
        }
      },

      onSuccess: (result) => {
        // Remove deleted items from cache
        removeDeletedFromCache(queryClient, keys, result.deleted);

        // Invalidate list queries
        invalidateQueries(queryClient, keys, 'delete', result.deleted);

        logger.debug(`[${name}] Batch delete: removed ${result.deleted.length} items from cache`);
      },

      ...options,
    });
  };

  // Return Hooks

  return {
    useBatchCreate,
    useBatchUpdate,
    useBatchDelete,
  };
}
