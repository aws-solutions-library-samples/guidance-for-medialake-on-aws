/**
 * Shared API Types
 *
 * Common type definitions for API requests and responses.
 */

// Response Types

/**
 * Standard API response wrapper for single entity
 */
export interface ApiResponse<T> {
  data: T;
  meta?: ResponseMeta;
}

/**
 * Standard API response wrapper for lists with cursor pagination.
 * Items and pagination are nested inside `data` so that `data` is always an object.
 */
export interface ApiListResponse<T> {
  data: {
    items: T[];
    pagination: CursorPagination;
  };
  meta?: ResponseMeta;
}

/**
 * Standard API response wrapper for non-paginated collections.
 * Items are nested inside `data` so that `data` is always an object.
 */
export interface ApiItemsResponse<T> {
  data: {
    items: T[];
  };
  meta?: ResponseMeta;
}

/**
 * Cursor-based pagination info
 */
export interface CursorPagination {
  /** Cursor for next page, null if no more pages */
  nextCursor: string | null;
  /** Whether there are more results */
  hasMore: boolean;
  /** Number of items per page */
  pageSize: number;
}

/**
 * Response metadata
 */
export interface ResponseMeta {
  /** Request ID */
  requestId?: string;
  /** Request correlation ID */
  correlationId: string;
  /** Request timestamp */
  timestamp: string;
  /** Response processing time in ms */
  processingTime?: number;
}

// Request Types

/**
 * Standard pagination parameters for list requests
 */
export interface PaginationParams {
  /** Maximum number of items to return */
  pageSize?: number;
  /** Cursor for pagination */
  cursor?: string;
}

/**
 * Standard sort parameters
 */
export interface SortParams {
  /** Field to sort by */
  sortBy?: string;
  /** Sort direction */
  sortOrder?: 'asc' | 'desc';
}

/**
 * Combined list query parameters
 */
export interface ListQueryParams extends PaginationParams, SortParams {
  /** Additional filter parameters */
  [key: string]: string | number | boolean | undefined;
}

// Entity Base Types

/**
 * Base entity with common fields
 */
export interface BaseEntity {
  /** Tenant ID for multi-tenancy */
  tenantId: string;
  /** Creation timestamp */
  createdAt: string;
  /** Last update timestamp */
  updatedAt: string;
}

/**
 * Entity with ownership tracking
 */
export interface OwnedEntity extends BaseEntity {
  /** Owner user ID */
  ownerId: string;
  /** Creator user ID */
  createdBy: string;
  /** Last updater user ID */
  updatedBy?: string;
}

// Mutation Types

/**
 * Create operation - omit auto-generated fields and optional key field
 */
export type CreateInput<T extends BaseEntity, K extends string = never> = Omit<
  T,
  K | 'tenantId' | 'createdAt' | 'updatedAt'
>;

/**
 * Update operation - partial data with required key field
 */
export type UpdateInput<T extends BaseEntity, K extends string = 'id'> = Partial<
  Omit<T, K | 'tenantId'>
> & { [key in K]: string };

// Query Key Types

/**
 * Query key scope types for cache invalidation
 */
export type QueryKeyScope = 'all' | 'lists' | 'list' | 'details' | 'detail' | 'custom';

/**
 * Generic query key factory return type
 */
export interface QueryKeyFactory<TFilters = Record<string, unknown>> {
  all: readonly string[];
  lists: () => readonly string[];
  list: (filters: TFilters) => readonly unknown[];
  details: () => readonly string[];
  detail: (id: string) => readonly unknown[];
  custom: (...parts: string[]) => readonly unknown[];
}

// Optimistic Update Types

/**
 * Context for optimistic update rollback.
 *
 * `previousLists` captures raw list cache values for rollback. The value is
 * intentionally `unknown` because a list cache may be either a flat `T[]`
 * (from `useList`) or an `InfiniteData<ApiListResponse<T>>` (from
 * `useInfiniteList`); rollback simply restores whatever was snapshotted.
 */
export interface OptimisticContext<T> {
  /** Previous data for rollback */
  previous?: T;
  /** Previous list data for rollback (shape-agnostic: flat array or InfiniteData) */
  previousLists?: Array<[readonly unknown[], unknown]>;
}

// Flexible API Hooks Types

// Path Template Types

/**
 * Path template can be a static string or a function that generates a path
 * @example
 * - Static: "/assets/{id}"
 * - Function: (params) => `/models/${params.provider}/${params.modelId}`
 */
export type PathTemplate = string | ((params: PathParams) => string);

/**
 * Parameters for path template interpolation
 * Maps parameter names to their values
 * @example { sessionId: "sess-123", messageId: "msg-456" }
 */
export type PathParams = Record<string, string | number | undefined>;

// Filter Operator Types

/**
 * Comparison operators for complex filters
 */
export type FilterOperator =
  | 'eq' // Equal to
  | 'neq' // Not equal to
  | 'gt' // Greater than
  | 'gte' // Greater than or equal to
  | 'lt' // Less than
  | 'lte' // Less than or equal to
  | 'contains' // String contains
  | 'startsWith' // String starts with
  | 'endsWith' // String ends with
  | 'in' // In array
  | 'nin'; // Not in array

/**
 * Filter value can be a simple value or an operator object
 * @example
 * - Simple: { status: "active" }
 * - Operator: { size_bytes: { operator: "gte", value: 1000000 } }
 */
export type FilterValue = string | number | boolean | null | FilterOperatorValue | FilterValueArray;

/**
 * Filter value with an operator
 */
export interface FilterOperatorValue {
  operator: FilterOperator;
  value: string | number | boolean | null;
}

/**
 * Array of filter values for 'in' and 'nin' operators
 */
export type FilterValueArray = Array<string | number | boolean>;

/**
 * Complex filters supporting nested operator syntax
 * @example
 * {
 *   status: "active",
 *   size_bytes: { operator: "gte", value: 1000000 },
 *   tags: { operator: "in", value: ["marketing", "sales"] },
 *   name: { operator: "contains", value: "video" }
 * }
 */
export type ComplexFilters = Record<string, FilterValue>;

// Nested Resource Types

/**
 * Configuration for nested sub-resources
 * @example
 * {
 *   name: "Message",
 *   parentResource: "chats",
 *   parentKeys: chatKeys,
 *   pathTemplate: "/chats/{sessionId}/messages",
 *   keys: messageKeys,
 *   invalidateParent: true
 * }
 */
export interface NestedResourceConfig<TFilters = Record<string, unknown>> {
  /** Resource name for logging (e.g., "Message") */
  name: string;

  /** Parent resource name (e.g., "chats") */
  parentResource: string;

  /** Parent query key factory */
  parentKeys: QueryKeyFactory<unknown>;

  /** Path template with parent parameters */
  pathTemplate: PathTemplate;

  /** Query keys factory for this resource */
  keys: QueryKeyFactory<TFilters>;

  /** Whether to invalidate parent queries on mutations (default: true) */
  invalidateParent?: boolean;

  /** Default stale time in ms */
  staleTime?: number;

  /** Enable optimistic updates (default: true) */
  optimisticUpdates?: boolean;
}

// Action Endpoint Types

/**
 * Configuration for action endpoints
 * @example
 * {
 *   action: "publish",
 *   method: "POST",
 *   useColonNotation: true  // /assets/{id}:publish
 * }
 */
export interface ActionConfig {
  /** Action name (e.g., "publish", "approve", "archive") */
  action: string;

  /** HTTP method for the action (default: "POST") */
  method?: 'POST' | 'PUT' | 'PATCH';

  /** Use colon notation (:action) vs slash (/action) (default: false) */
  useColonNotation?: boolean;

  /** Whether to invalidate parent queries (for nested resources) */
  invalidateParent?: boolean;
}

// Batch Operation Types

/**
 * Configuration for batch operations
 * @example
 * {
 *   enabled: true,
 *   basePath: "/assets/batch",
 *   method: "DELETE"
 * }
 */
export interface BatchOperationConfig {
  /** Whether this batch operation is enabled */
  enabled?: boolean;

  /** Base path for batch operations (default: basePath + "/batch") */
  basePath?: string;

  /** HTTP method for batch operation */
  method: 'POST' | 'PATCH' | 'DELETE';

  /** Transform request before sending */
  transformRequest?: (data: unknown) => unknown;

  /** Transform response after receiving */
  transformResponse?: (data: unknown) => unknown;
}

/**
 * Batch operations configuration
 */
export interface BatchOperationsConfig {
  /** Enable batch create */
  create?: boolean | BatchOperationConfig;

  /** Enable batch update */
  update?: boolean | BatchOperationConfig;

  /** Enable batch delete */
  delete?: boolean | BatchOperationConfig;
}

/**
 * Batch request payload
 */
export interface BatchRequest<TData = unknown> {
  /** Items to process in the batch */
  items: TData[];

  /** Optional batch size for chunking */
  batchSize?: number;
}

/**
 * Batch response payload
 */
export interface BatchResponse {
  /** Total items processed */
  total: number;

  /** Number of successful items */
  succeeded: number;

  /** Number of failed items */
  failed: number;

  /** Per-item results */
  results: Array<{
    id: string;
    status: 'success' | 'error';
    error?: Record<string, unknown>;
  }>;
}

// Search Types

/**
 * Configuration for POST search endpoint
 * @example
 * {
 *   enabled: true,
 *   path: "/assets/search",
 *   method: "POST"
 * }
 */
export interface SearchConfig {
  /** Whether search is enabled */
  enabled?: boolean;

  /** Search endpoint path (default: basePath + "/search") */
  path?: string;

  /** HTTP method (default: "POST") */
  method?: 'POST' | 'GET';

  /** Default stale time for search results */
  staleTime?: number;
}

/**
 * POST search request body
 */
export interface SearchRequest<TFilters = Record<string, unknown>> {
  /** Search query text */
  query?: string;

  /** Filters object */
  filters?: TFilters;

  /** Sort fields (prefix with "-" for descending) */
  sort?: string[];

  /** Maximum results to return */
  pageSize?: number;

  /** Pagination cursor */
  cursor?: string;
}

// Main Configuration Type

/**
 * Main configuration interface for flexible hooks factory
 * Extends the basic resource hooks config with advanced features
 */
export interface FlexibleHooksConfig<
  TEntity extends BaseEntity,
  TCreate = Omit<TEntity, keyof BaseEntity>,
  TUpdate = Partial<TCreate>,
  TFilters = Record<string, unknown>,
> {
  /** Resource name for logging (e.g., "Asset", "Collection") */
  name: string;

  /** Base API path (e.g., "/assets") - either this or pathTemplate is required */
  basePath?: string;

  /** Path template for dynamic paths (e.g., "/chats/{sessionId}/messages") */
  pathTemplate?: PathTemplate;

  /** Query key factory */
  keys: QueryKeyFactory<TFilters>;

  /** Transform API response to entity */
  transformResponse?: (data: unknown) => TEntity;

  /** Transform entity to API request */
  transformRequest?: (data: TCreate | TUpdate) => unknown;

  /** Default stale time in ms (default: 5 minutes) */
  staleTime?: number;

  /** Enable optimistic updates for mutations (default: true) */
  optimisticUpdates?: boolean;

  /** Default page size for list queries (default: 20) */
  defaultPageSize?: number;

  /** Action endpoints to generate hooks for */
  actions?: Record<string, ActionConfig>;

  /** POST search endpoint configuration */
  searchEndpoint?: SearchConfig;

  /** Batch operations configuration */
  batchOperations?: BatchOperationsConfig;

  /** Parent resource configuration (for nested resources) */
  parent?: {
    /** Parent resource name */
    resource: string;
    /** Parent query keys */
    keys: QueryKeyFactory<unknown>;
    /** Invalidate parent on change */
    invalidateOnChange?: boolean;
  };
}

// Path Template Parsing Types

/**
 * A segment in a parsed path template
 */
export type PathSegment =
  { type: 'static'; value: string } | { type: 'param'; name: string; required: boolean };

/**
 * Parsed path template result
 */
export interface ParsedPathTemplate {
  /** Original template string */
  template: string;
  /** Parsed segments */
  segments: PathSegment[];
  /** List of parameter names */
  params: string[];
}
