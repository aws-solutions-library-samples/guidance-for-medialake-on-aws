/**
 * Search Hook Factory
 *
 * Creates mutation hooks for POST-based search endpoints with support for:
 * - Complex filter objects in request body
 * - Sort configurations
 * - Pagination (cursor and offset)
 * - Request/response transformation
 * - Structured search queries
 *
 * Why Mutation not Query?
 * - POST-based search (criteria in body, not URL)
 * - Not automatically cached by React Query
 * - Each search is independent and intentional
 * - Better for complex filters that exceed URL length limits
 *
 * @example
 * ```ts
 * // Define search filters interface
 * interface AssetSearchFilters {
 *   status?: 'active' | 'archived';
 *   type?: string[];
 *   sizeMin?: number;
 *   sizeMax?: number;
 *   tags?: string[];
 * }
 *
 * // Create search hook
 * const useSearchAssets = createSearchHook<Asset, AssetSearchFilters>({
 *   name: 'Asset',
 *   basePath: '/v1/assets',
 *   endpoint: 'search', // defaults to "search"
 *   transformResponse: (data) => data as Asset[],
 * });
 *
 * // Use in a component
 * function AssetSearch() {
 *   const search = useSearchAssets({
 *     onSuccess: (results) => {
 *       logger.info(`Found ${results.length} assets`);
 *     },
 *   });
 *
 *   const handleSearch = () => {
 *     search.mutate({
 *       query: 'video',
 *       filters: {
 *         status: 'active',
 *         type: ['video', 'image'],
 *         sizeMin: 1000000,
 *       },
 *       sort: [
 *         { field: 'createdAt', order: 'desc' },
 *         { field: 'name', order: 'asc' }
 *       ],
 *       pagination: {
 *         pageSize: 50,
 *       },
 *     });
 *   };
 *
 *   return (
 *     <div>
 *       <button onClick={handleSearch}>Search</button>
 *       {search.data && <ResultsList items={search.data} />}
 *     </div>
 *   );
 * }
 * ```
 */

import { useMutation, type UseMutationOptions } from '@tanstack/react-query';
import { api } from './apiClient';
import { ApiError } from './errors';
import type { ApiItemsResponse } from './types';
import { logger } from '@/utils/logger';

// Configuration Types

/**
 * Configuration for search hook
 *
 * @template TEntity - Entity type returned in search results
 * @template TFilters - Shape of the filter object
 */
export interface SearchConfig<TEntity, TFilters> {
  /** Resource name for logging (e.g., "Asset", "Collection") */
  name: string;

  /** Base API path (e.g., "/v1/assets") */
  basePath: string;

  /** Search endpoint name (default: "search") */
  endpoint?: string;

  /** Transform response data to entity array */
  transformResponse?: (data: unknown[]) => TEntity[];

  /** Transform request before sending */
  transformRequest?: (request: SearchRequest<TFilters>) => unknown;
}

// Request/Response Types

/**
 * Sort configuration for a single field
 */
export interface SortConfig {
  /** Field name to sort by */
  field: string;

  /** Sort order */
  order: 'asc' | 'desc';
}

/**
 * Pagination configuration
 */
export interface PaginationConfig {
  /** Page number (for offset pagination) */
  page?: number;

  /** Number of items per page */
  pageSize?: number;

  /** Cursor for cursor-based pagination */
  cursor?: string;
}

/**
 * POST search request body
 *
 * @template TFilters - Shape of the filter object
 */
export interface SearchRequest<TFilters = Record<string, unknown>> {
  /** Text search query */
  query?: string;

  /** Structured filters object */
  filters?: TFilters;

  /** Sort configurations (applied in order) */
  sort?: SortConfig[];

  /** Pagination options */
  pagination?: PaginationConfig;
}

// Helper Functions

/**
 * Strip leading slash from path for Ky prefixUrl compatibility
 */
function normalizePath(path: string): string {
  return path.startsWith('/') ? path.slice(1) : path;
}

/**
 * Build the complete search endpoint URL
 */
function buildSearchUrl(basePath: string, endpoint: string): string {
  const normalizedPath = normalizePath(basePath);
  return `${normalizedPath}/${endpoint}`;
}

/**
 * Validate search configuration
 */
function validateSearchConfig<TEntity, TFilters>(config: SearchConfig<TEntity, TFilters>): void {
  if (!config.name || typeof config.name !== 'string') {
    throw new Error('[SearchHook] Invalid name: must be a non-empty string');
  }

  if (!config.basePath || typeof config.basePath !== 'string') {
    throw new Error(`[${config.name}] Invalid basePath: must be a non-empty string`);
  }
}

// Main Factory Function

/**
 * Create a search mutation hook for POST-based search endpoints
 *
 * Generates a mutation hook that handles complex search queries with:
 * - Text search queries
 * - Structured filter objects
 * - Multiple sort fields
 * - Cursor or offset pagination
 * - Request/response transformation
 *
 * Uses mutation (not query) because:
 * - POST method with body (not cacheable by URL)
 * - Search is an intentional action, not auto-fetching
 * - Complex filters may exceed URL length limits
 * - Different searches are independent
 *
 * @template TEntity - Entity type returned in search results
 * @template TFilters - Shape of the filter object (defaults to Record<string, unknown>)
 * @param config - Search hook configuration
 * @returns Hook factory for the search mutation
 *
 * @example
 * ```ts
 * // Simple search with text query
 * const useSearchAssets = createSearchHook<Asset, AssetFilters>({
 *   name: 'Asset',
 *   basePath: '/v1/assets',
 * });
 *
 * function SearchBar() {
 *   const search = useSearchAssets();
 *
 *   return (
 *     <input
 *       type="search"
 *       onChange={(e) => search.mutate({ query: e.target.value })}
 *     />
 *   );
 * }
 *
 * // Advanced search with filters and sorting
 * function AdvancedSearch() {
 *   const search = useSearchAssets({
 *     onSuccess: (results) => logger.info(`Found ${results.length} results`),
 *   });
 *
 *   const handleSearch = () => {
 *     search.mutate({
 *       query: 'video',
 *       filters: {
 *         status: 'active',
 *         type: ['video', 'image'],
 *         createdAfter: '2024-01-01',
 *       },
 *       sort: [
 *         { field: 'relevance', order: 'desc' },
 *         { field: 'createdAt', order: 'desc' }
 *       ],
 *       pagination: {
 *         pageSize: 20,
 *         cursor: nextCursor,
 *       },
 *     });
 *   };
 *
 *   return <button onClick={handleSearch}>Search</button>;
 * }
 *
 * // With response transformation
 * const useSearchCollections = createSearchHook<Collection, CollectionFilters>({
 *   name: 'Collection',
 *   basePath: '/v1/collections',
 *   transformResponse: (items: unknown[]) => {
 *     return items.map(item => item as Collection);
 *   },
 * });
 * ```
 */
export function createSearchHook<TEntity, TFilters = Record<string, unknown>>(
  config: SearchConfig<TEntity, TFilters>
): (
  options?: UseMutationOptions<TEntity[], ApiError, SearchRequest<TFilters>>
) => ReturnType<typeof useMutation<TEntity[], ApiError, SearchRequest<TFilters>>> {
  const {
    name,
    basePath,
    endpoint = 'search',
    transformResponse = (d) => d as TEntity[],
    transformRequest,
  } = config;

  // Validate configuration
  validateSearchConfig(config);

  // Build search URL
  const searchUrl = buildSearchUrl(basePath, endpoint);

  /**
   * Hook factory that creates the search mutation hook
   *
   * @param options - React Query mutation options
   * @returns useMutation hook configured for search
   */
  return (options?: UseMutationOptions<TEntity[], ApiError, SearchRequest<TFilters>>) => {
    return useMutation<TEntity[], ApiError, SearchRequest<TFilters>>({
      mutationFn: async (request: SearchRequest<TFilters>) => {
        try {
          // Log search request for debugging
          logger.debug(`[${name}] Search initiated`, {
            hasQuery: !!request.query,
            hasFilters: !!request.filters,
            sortFields: request.sort?.length || 0,
            pagination: request.pagination,
          });

          // Transform request if needed
          const requestBody = transformRequest ? transformRequest(request) : request;

          // Make POST request to search endpoint
          const response = await api.post<ApiItemsResponse<unknown>>(searchUrl, requestBody);

          // Transform response to entity array
          const results = transformResponse(response.data.items);

          logger.info(`[${name}] Search completed`, {
            resultCount: results.length,
            query: request.query,
            hasFilters: !!request.filters,
          });

          return results;
        } catch (error) {
          // Enhanced error logging with search context
          if (ApiError.isApiError(error)) {
            logger.error(`[${name}] Search failed`, {
              code: error.code,
              message: error.message,
              correlationId: error.correlationId,
              query: request.query,
              filters: request.filters,
            });
          } else {
            logger.error(`[${name}] Search failed with unexpected error`, {
              error: error instanceof Error ? error.message : String(error),
              query: request.query,
            });
          }
          throw error;
        }
      },

      onSuccess: (results, request) => {
        logger.debug(`[${name}] Search success handler`, {
          resultCount: results.length,
          query: request.query,
        });
      },

      onError: (error, request) => {
        // Error logging already handled in mutationFn, this is for consistency
        logger.debug(`[${name}] Search error handler called`, {
          code: ApiError.isApiError(error) ? error.code : 'unknown',
          query: request.query,
        });
      },

      ...options,
    });
  };
}

// Helper: Build Search Request

/**
 * Helper to build a search request with type safety
 *
 * Provides a convenient builder pattern for constructing search requests.
 *
 * @template TFilters - Shape of the filter object
 * @param query - Optional text query
 * @returns Builder object with chainable methods
 *
 * @example
 * ```ts
 * const searchRequest = buildSearchRequest<AssetFilters>('video')
 *   .withFilters({ status: 'active', type: ['video'] })
 *   .withSort([{ field: 'createdAt', order: 'desc' }])
 *   .withPagination({ pageSize: 20 })
 *   .build();
 *
 * search.mutate(searchRequest);
 * ```
 */
export function buildSearchRequest<TFilters = Record<string, unknown>>(query?: string) {
  const request: SearchRequest<TFilters> = { query };

  return {
    /**
     * Add filters to the search request
     */
    withFilters(filters: TFilters) {
      request.filters = filters;
      return this;
    },

    /**
     * Add sort configuration
     */
    withSort(sort: SortConfig[]) {
      request.sort = sort;
      return this;
    },

    /**
     * Add single sort field
     */
    withSortField(field: string, order: 'asc' | 'desc' = 'asc') {
      if (!request.sort) {
        request.sort = [];
      }
      request.sort.push({ field, order });
      return this;
    },

    /**
     * Add pagination configuration
     */
    withPagination(pagination: PaginationConfig) {
      request.pagination = pagination;
      return this;
    },

    /**
     * Build the final search request
     */
    build(): SearchRequest<TFilters> {
      return request;
    },
  };
}

// Common Search Patterns

/**
 * Common search patterns for quick setup
 *
 * @example
 * ```ts
 * // Simple text search
 * const textSearchRequest = searchPatterns.textOnly('video');
 *
 * // Filter-only search
 * const filterSearchRequest = searchPatterns.filtersOnly({ status: 'active' });
 *
 * // Combined search with sorting
 * const combinedRequest = searchPatterns.combined(
 *   'video',
 *   { status: 'active' },
 *   [{ field: 'createdAt', order: 'desc' }]
 * );
 * ```
 */
export const searchPatterns = {
  /**
   * Text-only search request
   */
  textOnly: <TFilters = Record<string, unknown>>(query: string): SearchRequest<TFilters> => ({
    query,
  }),

  /**
   * Filter-only search request
   */
  filtersOnly: <TFilters = Record<string, unknown>>(
    filters: TFilters
  ): SearchRequest<TFilters> => ({
    filters,
  }),

  /**
   * Combined text and filter search
   */
  combined: <TFilters = Record<string, unknown>>(
    query: string,
    filters: TFilters,
    sort?: SortConfig[]
  ): SearchRequest<TFilters> => ({
    query,
    filters,
    sort,
  }),

  /**
   * Paginated search request
   */
  paginated: <TFilters = Record<string, unknown>>(
    request: Omit<SearchRequest<TFilters>, 'pagination'>,
    pagination: PaginationConfig
  ): SearchRequest<TFilters> => ({
    ...request,
    pagination,
  }),
};
