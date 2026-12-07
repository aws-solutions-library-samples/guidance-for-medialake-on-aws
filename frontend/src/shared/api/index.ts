/**
 * Shared API Module
 *
 * Unified API client infrastructure with:
 * - Ky-based HTTP client with auth, retry, error handling
 * - React Query hooks factory for CRUD operations
 * - Typed error handling matching backend error codes
 * - Query key factories for cache management
 *
 * @example
 * ```ts
 * // 1. Initialize at app startup
 * import { initializeApiClient, createGlobalErrorHandler } from '@/shared/api';
 *
 * initializeApiClient({
 *   baseUrl: import.meta.env.VITE_API_BASE_URL,
 *   getAccessToken: () => authProvider.getAccessToken(),
 *   refreshTokens: () => authProvider.refreshTokens(),
 *   onAuthFailure: () => authProvider.signOut(),
 *   onError: createGlobalErrorHandler({
 *     onAuthRequired: () => router.navigate('/login'),
 *   }),
 * });
 *
 * // 2. Create hooks for a resource
 * import { createResourceHooks, createQueryKeys } from '@/shared/api';
 *
 * export const assetKeys = createQueryKeys<AssetFilters>('assets');
 * export const assetHooks = createResourceHooks<Asset>({
 *   name: 'Asset',
 *   basePath: '/assets',
 *   keys: assetKeys,
 * });
 *
 * // 3. Use in components
 * function AssetList() {
 *   const { data, isLoading } = assetHooks.useList({ status: 'active' });
 *   const createAsset = assetHooks.useCreate();
 *   // ...
 * }
 * ```
 */

// API Client

export {
  // Initialization
  initializeApiClient,
  resetApiClient,
  isApiClientInitialized,
  getApiClient,
  getApiBaseUrl,
  getApiAccessToken,
  // Convenience API object
  api,
  // Response helpers
  unwrapResponse,
  unwrapListResponse,
  // Error normalization
  normalizeHttpErrorBody,
  // Types
  type ApiClientConfig,
  type RequestOptions,
} from './apiClient';

// Error Handling

export {
  // Error class
  ApiError,
  // Error codes
  API_ERROR_CODES,
  STATUS_TO_ERROR_CODE,
  // Types
  type ApiErrorCode,
  type ApiErrorResponseBody,
  type FieldValidationError,
  type RateLimitInfo,
} from './errors';

export {
  // Hook
  useApiError,
  // Global handler factory
  createGlobalErrorHandler,
  // Types
  type UseApiErrorOptions,
  type UseApiErrorReturn,
  type GlobalErrorHandlerOptions,
} from './useApiError';

// Query Keys

export {
  // Factory
  createQueryKeys,
  // Pre-built keys for the cross-feature Me service
  meKeys,
  favoriteKeys,
  recentAssetKeys,
  searchHistoryKeys,
  savedSearchKeys,
  // Utilities
  matchesQueryKey,
  createQueryPredicate,
  // Filter types
  type FavoriteFilters,
} from './queryKeys';

// Resource Hooks Factory

export {
  // Main factory
  createResourceHooks,
  // Types
  type ResourceHooksConfig,
  type ResourceHooks,
} from './createResourceHooks';

// Optimistic List Cache Helpers (read-your-writes)

/**
 * Shape-agnostic helpers for keeping list caches consistent with the acting
 * user's own create/update/delete BEFORE the eventually-consistent read store
 * has projected the change. Used by the hook factories and available to
 * bespoke hooks that cannot use the factory directly (composite keys,
 * non-standard pagination, raw-response caches, etc.).
 *
 * They transparently handle every list cache shape in use: flat `TEntity[]`,
 * `InfiniteData<ApiListResponse<TEntity>>`, and a bare single-page
 * `ApiListResponse<TEntity>`.
 */
export {
  DEFAULT_RECONCILE_DELAY_MS,
  isPlainObject,
  isInfiniteListData,
  getEntityKey,
  extractFiltersFromKey,
  transformListCache,
  defaultMatchesFilter,
  insertEntityIntoLists,
  removeEntityFromLists,
  patchEntityInLists,
  snapshotLists,
  restoreLists,
  scheduleListReconcile,
  type InsertEntityOptions,
} from './optimisticListCache';

// Types

export type {
  // Response types
  ApiResponse,
  ApiListResponse,
  ApiItemsResponse,
  CursorPagination,
  ResponseMeta,
  // Request types
  PaginationParams,
  SortParams,
  ListQueryParams,
  // Entity types
  BaseEntity,
  OwnedEntity,
  CreateInput,
  UpdateInput,
  // Query key types
  QueryKeyScope,
  QueryKeyFactory,
  // Optimistic update types
  OptimisticContext,
} from './types';

// Flexible API Hooks (Complex Patterns)

/**
 * Flexible API Hooks - Advanced patterns for complex API designs
 *
 * This module provides specialized factories for API patterns that go beyond
 * simple REST CRUD operations. Use these when your API requires:
 *
 * - **Nested Sub-Resources**: Resources scoped to a parent (e.g., `/chats/{id}/messages`)
 * - **Action Endpoints**: Custom operations on resources (e.g., `/assets/{id}:publish`)
 * - **Batch Operations**: Process multiple items in one request (e.g., `POST /assets/batch`)
 * - **POST Search**: Complex search with JSON body (e.g., `POST /assets/search`)
 * - **Complex Filters**: Advanced operators (e.g., `?filter[size][gte]=1000000`)
 * - **Dynamic Path Templates**: Multiple path parameters (e.g., `/models/{provider}/{id}`)
 *
 * **When to use:**
 * - Your API follows patterns documented in
 * - You need more than basic list/detail/create/update/delete operations
 * - Simple `createResourceHooks()` doesn't cover your use case
 *
 * **When NOT to use:**
 * - Simple REST endpoints - use `createResourceHooks()` instead
 * - Basic CRUD operations with standard filters
 *
 * **Full documentation:** `frontend/src/shared/api/flexible/README.md`
 *
 * @example
 * ```ts
 * // Nested resources (messages under chat sessions)
 * const messageHooks = createNestedResourceHooks({
 *   name: 'Message',
 *   parentPath: 'chats',
 *   resourcePath: 'messages',
 *   keys: createNestedQueryKeys('messages', 'chats'),
 * });
 *
 * // Action endpoints (publish asset)
 * const usePublishAsset = createFlexibleActionMutation({
 *   name: 'PublishAsset',
 *   basePath: 'assets/{id}',
 *   action: 'publish',
 *   useColonNotation: true,  // /assets/123:publish
 * });
 *
 * // Complex filters
 * const filters = createFilterBuilder()
 *   .where('status', 'active')
 *   .compare('size_bytes', 'gte', 1000000)
 *   .in('tags', ['video', 'marketing'])
 *   .build();
 * ```
 */
export {
  // Nested Resources
  createNestedResourceHooks,
  createNestedQueryKeys,
  type NestedResourceConfig,
  type NestedResourceHooks,
  type NestedQueryKeyFactory,
} from './createNestedResourceHooks';

export {
  // Action Endpoints
  createActionMutation as createFlexibleActionMutation,
  invalidationPatterns,
  extractPathParams,
  buildActionUrl,
  type ActionMutationConfig as FlexibleActionMutationConfig,
} from './createFlexibleActionMutation';

export {
  // Batch Operations
  createBatchOperation,
  type BatchOperationConfig,
  type BatchOperationHooks,
  type BatchCreateRequest,
  type BatchUpdateRequest,
  type BatchDeleteRequest,
  type BatchCreateResponse,
  type BatchUpdateResponse,
  type BatchDeleteResponse,
  type FailureDetail,
} from './createBatchOperation';

export {
  // Search Hooks
  createSearchHook,
  buildSearchRequest,
  searchPatterns,
  type SearchConfig,
  type SearchRequest,
  type SortConfig,
  type PaginationConfig,
} from './createSearchHook';

export {
  // Path Templates
  resolvePath,
  parsePath,
  validatePathParams,
  extractParams,
  buildPath,
  normalizePath,
  hasParams,
} from './pathTemplates';

export {
  // Filter Builder
  createFilterBuilder,
  buildComplexFilters,
  mergeFilters,
  toComplexFilters,
  FilterBuilder,
  isFilterOperator,
  isValidOperator,
  normalizeFilterValue,
} from './filterBuilder';

// Additional flexible types from types.ts
export type {
  // Path template types
  PathTemplate,
  PathParams,
  PathSegment,
  ParsedPathTemplate,
  // Filter types
  FilterOperator,
  FilterValue,
  FilterOperatorValue,
  FilterValueArray,
  ComplexFilters,
  // Configuration types
  ActionConfig,
  FlexibleHooksConfig,
  BatchOperationsConfig,
  BatchRequest,
  BatchResponse,
  NestedResourceConfig as NestedResourceConfigType,
  SearchConfig as SearchConfigType,
} from './types';

// Canonical page-size values for list requests (see ./pagination).
export {
  PAGE_SIZE_OPTIONS,
  DEFAULT_INFINITE_PAGE_SIZE,
  MAX_PAGE_SIZE,
  isPageSizeOption,
  coercePageSize,
} from './pagination';
export type { PageSizeOption } from './pagination';

// Cursor paging primitives. `useCursorPages` reads a list to the end once;
// `useCursorInfiniteList` pages it on demand and drives the data grid's server mode.
export {
  useCursorPages,
  type UseCursorPagesOptions,
  type CursorPagesResult,
} from './useCursorPages';
export {
  useCursorInfiniteList,
  latestMeta,
  type CursorInfiniteListOptions,
  type CursorListPage,
} from './useCursorInfiniteList';
