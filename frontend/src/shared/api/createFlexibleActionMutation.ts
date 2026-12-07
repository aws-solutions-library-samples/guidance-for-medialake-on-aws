/**
 * Action Mutation Factory
 *
 * Creates mutation hooks for resource action endpoints with support for:
 * - Dual notation: colon notation (:action) and slash notation (/action)
 * - Path parameter extraction and validation
 * - Query parameter support
 * - Request/response transformation
 * - Custom cache invalidation
 *
 * @example
 * ```ts
 * // Colon notation: POST /assets/123:publish
 * const usePublishAsset = createActionMutation<Asset, { id: string; notify?: boolean }>({
 *   name: 'PublishAsset',
 *   basePath: 'assets',
 *   action: 'publish',
 *   useColonNotation: true,
 *   invalidateKeys: (queryClient, { id }) => [
 *     assetKeys.detail(id),
 *     assetKeys.lists(),
 *   ],
 * });
 *
 * // Slash notation: POST /reviews/456/approve
 * const useApproveReview = createActionMutation<Review, { id: string; reason: string }>({
 *   name: 'ApproveReview',
 *   basePath: 'reviews',
 *   action: 'approve',
 *   useColonNotation: false,
 *   method: 'POST',
 * });
 *
 * // Complex path with nested parameters
 * const useInvokeLambda = createActionMutation<InvokeResult, { orgId: string; functionId: string; payload: unknown }>({
 *   name: 'InvokeLambda',
 *   basePath: 'orgs/{orgId}/functions/{functionId}',
 *   action: 'invoke',
 *   useColonNotation: true,
 * });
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
import { resolvePath, parsePath } from './pathTemplates';
import type { PathTemplate, PathParams } from './types';
import { logger } from '@/utils/logger';

// Configuration Types

/**
 * Configuration for creating action mutation hooks
 *
 * @template TResult - Type of the action result
 * @template TVariables - Type of the mutation variables (must include path params)
 */
export interface ActionMutationConfig<TResult, TVariables extends Record<string, unknown>> {
  /** Action name for logging (e.g., "PublishAsset", "ApproveReview") */
  name: string;

  /** Base path or path template (e.g., "assets", "assets/{id}", "orgs/{orgId}/teams/{teamId}") */
  basePath: string | PathTemplate;

  /**
   * Action verb appended to the resolved path (e.g. "publish", "approve").
   * Omit for a plain method call on the resolved path itself — e.g. a
   * nested-resource delete `DELETE collections/{collectionId}/members/{userId}`.
   */
  action?: string;

  /** HTTP method for the action (default: "POST"). */
  method?: 'POST' | 'PUT' | 'PATCH' | 'DELETE';

  /** Use colon notation (:action) vs slash notation (/action) (default: false) */
  useColonNotation?: boolean;

  /**
   * Build the request body from the variables. Defaults to the NON-PATH
   * variables (path params are interpolated into the URL and never duplicated
   * in the body). Return `undefined` to send no body.
   */
  transformRequest?: (variables: TVariables) => unknown;

  /**
   * Opt-in query-string parameters. By default NO query params are sent — the
   * non-path variables form the request body, not the URL. Use this only for
   * genuine query flags (e.g. `({ notify }) => ({ notify })`).
   */
  searchParams?: (
    variables: TVariables
  ) => Record<string, string | number | boolean | Array<string | number> | null | undefined>;

  /** Transform response data after receiving */
  transformResponse?: (data: unknown) => TResult;

  /** Query keys to invalidate on success */
  invalidateKeys?: (queryClient: QueryClient, variables: TVariables) => unknown[][];
}

// Helper: Extract Path Parameters

/**
 * Extract path parameters from variables based on path template
 *
 * Identifies which variable keys correspond to path parameters
 * by parsing the path template and extracting matching values.
 *
 * @param variables - All mutation variables
 * @param pathTemplate - Path template string or function
 * @returns Object containing only path parameters
 *
 * @example
 * ```ts
 * // Simple path
 * extractPathParams({ id: '123', notify: true }, 'assets/{id}');
 * // Returns: { id: '123' }
 *
 * // Complex path
 * extractPathParams(
 *   { orgId: 'org-1', teamId: 'team-2', role: 'admin' },
 *   'orgs/{orgId}/teams/{teamId}'
 * );
 * // Returns: { orgId: 'org-1', teamId: 'team-2' }
 * ```
 */
export function extractPathParams<T extends Record<string, unknown>>(
  variables: T,
  pathTemplate: string | PathTemplate
): PathParams {
  // If path template is a function, we can't extract params statically
  // Return all variables and let the function decide
  if (typeof pathTemplate === 'function') {
    return variables as PathParams;
  }

  // Parse template to find parameter names
  const parsed = parsePath(pathTemplate);
  const pathParams: PathParams = {};

  // Extract only the parameters defined in the template
  for (const paramName of parsed.params) {
    const value = variables[paramName];
    if (value !== undefined && value !== null) {
      pathParams[paramName] = String(value);
    }
  }

  return pathParams;
}

// Helper: Build Action URL

/**
 * Build the complete action URL with path, action notation, and query params
 *
 * Constructs the URL by:
 * 1. Resolving path parameters in the template
 * 2. Appending the action with appropriate notation (: or /)
 * 3. Adding query parameters from non-path variables
 *
 * @param config - Action mutation configuration
 * @param variables - All mutation variables
 * @returns Complete URL string with query parameters
 *
 * @example
 * ```ts
 * // Colon notation with query params
 * buildActionUrl(
 *   { basePath: 'assets/{id}', action: 'publish', useColonNotation: true },
 *   { id: '123', notify: true }
 * );
 * // Returns: 'assets/123:publish?notify=true'
 *
 * // Slash notation without query params
 * buildActionUrl(
 *   { basePath: 'reviews', action: 'approve', useColonNotation: false },
 *   { id: '456', reason: 'approved' }
 * );
 * // Returns: 'reviews/456/approve?reason=approved'
 *
 * // Complex nested path
 * buildActionUrl(
 *   { basePath: 'orgs/{orgId}/functions/{functionId}', action: 'invoke', useColonNotation: true },
 *   { orgId: 'org-1', functionId: 'fn-2', async: true }
 * );
 * // Returns: 'orgs/org-1/functions/fn-2:invoke?async=true'
 * ```
 */
export function buildActionUrl<T extends Record<string, unknown>>(
  config: Pick<
    ActionMutationConfig<unknown, T>,
    'basePath' | 'action' | 'useColonNotation' | 'searchParams'
  >,
  variables: T
): string {
  const { basePath, action, useColonNotation = false, searchParams } = config;

  // Resolve the base path. For string templates, URL-encode each interpolated
  // path-param value (function templates build their own path).
  let resolvedPath: string;
  if (typeof basePath === 'function') {
    resolvedPath = resolvePath(basePath, extractPathParams(variables, basePath));
  } else if (basePath.includes('{')) {
    const pathParams = extractPathParams(variables, basePath);
    const encoded: PathParams = {};
    for (const [key, value] of Object.entries(pathParams)) {
      encoded[key] = encodeURIComponent(String(value));
    }
    resolvedPath = resolvePath(basePath, encoded);
  } else {
    resolvedPath = basePath;
  }

  // Strip leading slash from basePath for Ky prefixUrl compatibility
  if (resolvedPath.startsWith('/')) {
    resolvedPath = resolvedPath.slice(1);
  }

  // Append the action verb (if provided) using the chosen notation. When no
  // action is given, the URL is the resolved path itself (e.g. a nested-resource
  // delete on `collections/{id}/members/{userId}`).
  let url = resolvedPath;
  if (action && action.trim() !== '') {
    url = useColonNotation
      ? `${resolvedPath}:${action}` // Colon notation: assets/123:publish
      : `${resolvedPath}/${action}`; // Slash notation: assets/123/publish
  }

  // Query params are OPT-IN via `searchParams`. Non-path variables are the
  // request body, not the URL — so request payloads never leak into the query
  // string.
  if (searchParams) {
    const queryString = buildSearchString(searchParams(variables));
    if (queryString) {
      url = `${url}?${queryString}`;
    }
  }

  return url;
}

/**
 * Build a query string from an explicit search-params object. Skips
 * undefined/null/empty values; arrays produce repeated keys.
 */
function buildSearchString(
  source: Record<string, string | number | boolean | Array<string | number> | null | undefined>
): string {
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(source)) {
    if (value === undefined || value === null || value === '') continue;
    if (Array.isArray(value)) {
      value.forEach((v) => params.append(key, String(v)));
    } else {
      params.set(key, String(value));
    }
  }
  return params.toString();
}

/**
 * Compute the default request body: the variables that are NOT path params
 * (path params are interpolated into the URL and must not be duplicated in the
 * body). Returns `undefined` when there are no body fields, so no body is sent.
 * For function templates the path params can't be determined statically, so
 * provide `transformRequest` to control the body explicitly.
 */
function defaultRequestBody<T extends Record<string, unknown>>(
  variables: T,
  basePath: string | PathTemplate
): Record<string, unknown> | undefined {
  if (typeof basePath === 'function') return undefined;
  const pathParamKeys = new Set(basePath.includes('{') ? parsePath(basePath).params : []);
  const body: Record<string, unknown> = {};
  for (const [key, value] of Object.entries(variables)) {
    if (pathParamKeys.has(key) || value === undefined) continue;
    body[key] = value;
  }
  return Object.keys(body).length > 0 ? body : undefined;
}

/**
 * Issue a DELETE request, sending a JSON body only when one is provided
 * (the unified `api.delete` helper does not accept a body). Handles 204/empty
 * responses gracefully.
 */
async function deleteWithOptionalBody(url: string, body: unknown): Promise<unknown> {
  if (body === undefined) {
    return api.delete(url);
  }
  const response = await api.raw().delete(url, { json: body });
  if (response.status === 204 || response.headers.get('content-length') === '0') {
    return undefined;
  }
  return response.json();
}

// Main Factory Function

/**
 * Create an action mutation hook for resource actions
 *
 * Generates a reusable mutation hook that handles:
 * - URL construction with path parameters
 * - Action notation (colon or slash)
 * - Query parameter encoding
 * - Request/response transformation
 * - Cache invalidation
 *
 * @template TResult - Type of the action result
 * @template TVariables - Type of mutation variables (must include path params)
 * @param config - Action mutation configuration
 * @returns Hook factory that creates useMutation hooks
 *
 * @example
 * ```ts
 * // Define the mutation hook
 * const usePublishAsset = createActionMutation<Asset, { id: string; notify?: boolean }>({
 *   name: 'PublishAsset',
 *   basePath: 'assets',
 *   action: 'publish',
 *   useColonNotation: true,
 *   transformResponse: (data) => data as Asset,
 *   invalidateKeys: (queryClient, { id }) => [
 *     assetKeys.detail(id),
 *     assetKeys.lists(),
 *   ],
 * });
 *
 * // Use in a component
 * function AssetActions({ assetId }: { assetId: string }) {
 *   const publish = usePublishAsset();
 *
 *   const handlePublish = () => {
 *     publish.mutate({ id: assetId, notify: true });
 *   };
 *
 *   return <button onClick={handlePublish}>Publish</button>;
 * }
 * ```
 */
export function createActionMutation<TResult, TVariables extends Record<string, unknown>>(
  config: ActionMutationConfig<TResult, TVariables>
) {
  const {
    name,
    basePath,
    action,
    method = 'POST',
    useColonNotation = false,
    transformRequest,
    searchParams,
    transformResponse = (d) => d as TResult,
    invalidateKeys,
  } = config;

  // Validate basePath
  if (!basePath || (typeof basePath !== 'string' && typeof basePath !== 'function')) {
    throw new Error(`[${name}] Invalid basePath: must be a string or PathTemplate function`);
  }

  /**
   * Hook factory that creates the mutation hook
   */
  return (options?: UseMutationOptions<TResult, ApiError, TVariables>) => {
    const queryClient = useQueryClient();

    return useMutation<TResult, ApiError, TVariables>({
      mutationFn: async (variables: TVariables) => {
        try {
          // Build the action URL (query params are opt-in via `searchParams`)
          const url = buildActionUrl(
            { basePath, action, useColonNotation, searchParams },
            variables
          );

          // Prepare request body: explicit transformRequest, else the non-path
          // variables (path params live in the URL, never duplicated in the body)
          const requestBody = transformRequest
            ? transformRequest(variables)
            : defaultRequestBody(variables, basePath);

          // Make the request with appropriate method
          let response: unknown;
          switch (method) {
            case 'POST':
              response = await api.post(url, requestBody);
              break;
            case 'PUT':
              response = await api.put(url, requestBody);
              break;
            case 'PATCH':
              response = await api.patch(url, requestBody);
              break;
            case 'DELETE':
              response = await deleteWithOptionalBody(url, requestBody);
              break;
            default:
              throw new Error(`[${name}] Unsupported HTTP method: ${method}`);
          }

          // Transform and return response
          return transformResponse(response);
        } catch (error) {
          // Add context to error for debugging
          if (ApiError.isApiError(error)) {
            logger.error(`[${name}] Action failed`, {
              action,
              variables,
              code: error.code,
              message: error.message,
              correlationId: error.correlationId,
            });
          } else {
            logger.error(`[${name}] Action failed with unexpected error`, {
              action,
              variables,
              error: error instanceof Error ? error.message : String(error),
            });
          }
          throw error;
        }
      },

      onSuccess: (_result, variables) => {
        // Invalidate specified query keys
        if (invalidateKeys) {
          try {
            const keysToInvalidate = invalidateKeys(queryClient, variables);
            keysToInvalidate.forEach((key) => {
              queryClient.invalidateQueries({ queryKey: key });
            });
            logger.debug(`[${name}] Invalidated ${keysToInvalidate.length} query keys`);
          } catch (error) {
            logger.warn(`[${name}] Failed to invalidate queries`, {
              error: error instanceof Error ? error.message : String(error),
            });
          }
        }

        logger.info(`[${name}] Action completed successfully`, {
          action,
          variables,
        });
      },

      onError: (error, variables) => {
        // Error logging is handled in mutationFn, but we keep this for consistency
        logger.debug(`[${name}] Action mutation error handler called`, {
          action,
          variables,
          code: ApiError.isApiError(error) ? error.code : 'unknown',
        });
      },

      ...options,
    });
  };
}

// Common Invalidation Patterns

/**
 * Common cache invalidation patterns for action mutations
 *
 * @example
 * ```ts
 * const usePublishAsset = createActionMutation<Asset, { id: string }>({
 *   name: 'PublishAsset',
 *   basePath: 'assets',
 *   action: 'publish',
 *   invalidateKeys: invalidationPatterns.detailAndLists(assetKeys, (vars) => vars.id),
 * });
 * ```
 */
export const invalidationPatterns = {
  /**
   * Invalidate only the detail query for the affected resource
   */
  detailOnly: <TVariables extends { id: string }>(keys: { detail: (id: string) => unknown[] }) => {
    return (_queryClient: QueryClient, variables: TVariables) => [keys.detail(variables.id)];
  },

  /**
   * Invalidate only list queries
   */
  listsOnly: <TVariables>(keys: { lists: () => unknown[] }) => {
    // eslint-disable-next-line @typescript-eslint/no-unused-vars
    return (_qc: QueryClient, _v: TVariables) => [keys.lists()];
  },

  /**
   * Invalidate both detail and list queries
   */
  detailAndLists: <TVariables extends { id: string }>(keys: {
    detail: (id: string) => unknown[];
    lists: () => unknown[];
  }) => {
    return (_queryClient: QueryClient, variables: TVariables) => [
      keys.detail(variables.id),
      keys.lists(),
    ];
  },

  /**
   * Invalidate all queries for a resource
   */
  all: <TVariables>(keys: { all: unknown[] }) => {
    // eslint-disable-next-line @typescript-eslint/no-unused-vars
    return (_qc: QueryClient, _v: TVariables) => [keys.all];
  },

  /**
   * Custom invalidation with ID extractor
   */
  custom: <TVariables>(
    keys: { detail: (id: string) => unknown[]; lists: () => unknown[] },
    extractId: (variables: TVariables) => string
  ) => {
    return (_queryClient: QueryClient, variables: TVariables) => {
      const id = extractId(variables);
      return [keys.detail(id), keys.lists()];
    };
  },
};
