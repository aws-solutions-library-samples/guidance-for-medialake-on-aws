/**
 * Unified API Client
 *
 * Single Ky-based HTTP client with:
 * - Automatic token injection from auth provider
 * - 401 handling with token refresh + retry
 * - Typed error responses matching backend
 * - Correlation ID headers for request tracing
 * - Request/response logging via centralized logger
 * - Configurable retry with exponential backoff
 *
 * @example
 * ```ts
 * // Initialize once at app startup
 * initializeApiClient({
 *   baseUrl: import.meta.env.VITE_API_BASE_URL,
 *   getAccessToken: () => authProvider.getAccessToken(),
 *   refreshTokens: () => authProvider.refreshTokens(),
 *   onAuthFailure: () => authProvider.signOut(),
 * });
 *
 * // Use throughout the app
 * const assets = await api.get<Asset[]>('/assets');
 * const created = await api.post<Asset>('/assets', { name: 'My Asset' });
 * ```
 */

import ky, { type KyInstance, type Options, HTTPError, TimeoutError } from 'ky';
import { logger } from '@/utils/logger';
import { getActiveSpaceId, SPACE_ID_HEADER } from './activeSpace';
import {
  ApiError,
  STATUS_TO_ERROR_CODE,
  type ApiErrorResponseBody,
  type RateLimitInfo,
} from './errors';

// Configuration Types

/**
 * Configuration for initializing the API client
 */
export interface ApiClientConfig {
  /** Base URL for API requests (e.g., 'https://api.example.com/v1') */
  baseUrl: string;

  /** Function to get the current access token (returns null if not authenticated) */
  getAccessToken: () => Promise<string | null>;

  /** Function to refresh tokens, returns new access token */
  refreshTokens: () => Promise<string>;

  captureAuthRefreshOwner?: () => unknown;

  /** Verify that an owner captured before refresh still owns the auth session. */
  isAuthRefreshOwnerCurrent?: (owner: unknown) => boolean;

  /** Callback when token refresh fails - should trigger sign out */
  onAuthFailure: (owner?: unknown) => void;

  /** Optional callback for all API errors (for global error handling/reporting) */
  onError?: (error: ApiError) => void;

  /** Request timeout in milliseconds (default: 30000) */
  timeout?: number;

  /** Enable request/response logging (default: true in dev, false in prod) */
  enableLogging?: boolean;
}

/**
 * Extended request options
 */
export interface RequestOptions extends Omit<Options, 'json'> {
  /** Skip authentication header injection */
  skipAuth?: boolean;
  /** Skip error transformation to ApiError */
  skipErrorTransform?: boolean;
  /** Custom correlation ID (auto-generated if not provided) */
  correlationId?: string;
  /**
   * Skip the global error handler ({@link ApiClientConfig.onError}) for this
   * request. The error is still transformed to an {@link ApiError} and thrown,
   * so callers can handle it locally — it just won't surface as a
   * `[GlobalApiError]` log or trigger global side-effects. Use for requests
   * whose failures are expected and handled at the call site (e.g. probing an
   * optional resource that may legitimately 404).
   */
  suppressGlobalError?: boolean;
  /**
   * HTTP statuses the caller reads as a normal answer (for example 404 for a
   * preference that is not set yet). The error is still thrown to the caller,
   * but those statuses skip the global error handler; every other status is
   * reported as usual.
   */
  expectedStatuses?: readonly number[];
}

// Error normalization

/**
 * Normalize a parsed HTTP error body into a well-formed {@link ApiErrorResponseBody}.
 *
 * The backend error envelope is `{ error: {...}, meta: {...} }` and does NOT carry
 * a top-level `status`; API Gateway / custom-authorizer denials (e.g. a 403 Deny
 * policy) return an entirely different shape with no `error` object at all. In both
 * cases `body.status` is undefined, which previously left `ApiError.status`
 * undefined — defeating the 4xx retry-suppression in `shouldRetryQuery` and causing
 * 403/404 retry storms (see N-2). This always stamps the authoritative HTTP status
 * and synthesizes a status-derived `error.code`/`message` when the body omits them,
 * while preserving any backend-provided code/message/field/details.
 *
 * @param body The parsed JSON error body (may be partial or a non-envelope shape).
 * @param status The authoritative HTTP status from the response.
 * @param correlationId Correlation id resolved from response/request headers.
 */
export function normalizeHttpErrorBody(
  body: Partial<ApiErrorResponseBody> | null | undefined,
  status: number,
  correlationId: string
): ApiErrorResponseBody {
  // Powertools' own exceptions (`raise BadRequestError("…")`, and request-model
  // validation) answer with `{statusCode, message}` rather than the standard
  // `{error: {...}}` envelope. That message is the only reason the server gave —
  // "configuration.settings.identity: Extra inputs are not permitted" — and
  // replacing it with "HTTP 400 error" threw it away.
  const bare = (body as { message?: unknown } | null | undefined)?.message;
  const bareMessage = typeof bare === 'string' && bare.trim() !== '' ? bare : undefined;
  return {
    ...body,
    status,
    error: {
      code: STATUS_TO_ERROR_CODE[status] || 'UNKNOWN_ERROR',
      message: bareMessage ?? `HTTP ${status} error`,
      correlationId,
      timestamp: new Date().toISOString(),
      // Preserve whatever the backend envelope provided, overriding the
      // status-derived defaults above.
      ...(body?.error ?? {}),
    },
  };
}

// Module State

let clientInstance: KyInstance | null = null;
let clientConfig: ApiClientConfig | null = null;
let clientGeneration = 0;
let refreshFlight: { generation: number; owner: unknown; promise: Promise<string> } | null = null;

// Initialization

/**
 * Initialize the API client. Must be called once at app startup.
 *
 * @param config - Configuration options
 * @throws Error if called more than once without reset
 *
 * @example
 * ```tsx
 * // In your app initialization (e.g., App.tsx or main.tsx)
 * import { initializeApiClient } from '@/shared/api';
 *
 * initializeApiClient({
 *   baseUrl: import.meta.env.VITE_API_BASE_URL,
 *   getAccessToken: async () => authProvider.getAccessToken(),
 *   refreshTokens: async () => {
 *     const tokens = await authProvider.refreshTokens();
 *     return tokens.accessToken;
 *   },
 *   onAuthFailure: () => authProvider.signOut(),
 * });
 * ```
 */
export function initializeApiClient(config: ApiClientConfig): void {
  if (clientInstance) {
    logger.warn('[ApiClient] Client already initialized, resetting');
  }

  clientConfig = config;
  const generation = ++clientGeneration;
  const isDev = import.meta.env.DEV;
  const enableLogging = config.enableLogging ?? isDev;

  clientInstance = ky.create({
    prefixUrl: config.baseUrl,
    timeout: config.timeout ?? 30000,
    retry: {
      limit: 3,
      methods: ['get', 'head', 'options'],
      statusCodes: [408, 500, 502, 503, 504],
      backoffLimit: 10000,
      // Our beforeError hook replaces ky's HTTPError with ApiError, so ky's
      // built-in `statusCodes` gate (which requires an HTTPError instance)
      // never runs and every failed GET would be retried — a 403/404 retry
      // storm at the HTTP layer. `shouldRetry` takes precedence over all
      // built-in checks: re-apply the transient-only policy against the
      // ApiError status and let non-HTTP errors (network) use defaults.
      shouldRetry: ({ error }) => {
        if (ApiError.isApiError(error)) {
          return [408, 500, 502, 503, 504].includes(error.status);
        }
        // Fall through to ky's default behavior for non-ApiError failures.
        return undefined;
      },
    },
    hooks: {
      beforeRequest: [
        // Add correlation ID
        async (request) => {
          const correlationId = crypto.randomUUID();
          request.headers.set('X-Correlation-Id', correlationId);
          request.headers.set('X-Request-Start', Date.now().toString());
        },

        // X-Space-Id: the Space the user has open, if any (a claim; the server decides nothing on it)
        async (request) => {
          const spaceId = getActiveSpaceId();
          if (spaceId) request.headers.set(SPACE_ID_HEADER, spaceId);
        },

        // X-Origin-Verify: required by backend when using CloudFront; in local dev
        // the proxy does not add it, so we inject it from env when set.
        async (request) => {
          const value = import.meta.env.VITE_ORIGIN_VERIFY_HEADER_VALUE;
          if (value) {
            request.headers.set('X-Origin-Verify', value);
          }
        },

        // Inject auth token
        async (request, options) => {
          const opts = options as RequestOptions;
          if (opts.skipAuth) return;

          try {
            const token = await config.getAccessToken();
            if (token) {
              request.headers.set('Authorization', `Bearer ${token}`);
            }
          } catch (error) {
            logger.warn('[ApiClient] Failed to get access token', {
              error: error instanceof Error ? error.message : String(error),
            });
          }
        },

        // Log request
        async (request) => {
          if (!enableLogging) return;

          logger.debug('[ApiClient] Request', {
            method: request.method,
            url: request.url,
            correlationId: request.headers.get('X-Correlation-Id'),
          });
        },
      ],

      afterResponse: [
        // Handle 401 with token refresh
        async (request, options, response) => {
          if (response.status !== 401) return response;

          const opts = options as RequestOptions;
          if (opts.skipAuth) return response;

          // Check if this is already a retry after refresh
          if (request.headers.get('X-Token-Refreshed')) {
            return response;
          }

          try {
            // Coordinate refresh only for this API-client/auth-session owner.
            const { token: newToken, owner } = await coordinateTokenRefresh(config, generation);
            if (
              generation !== clientGeneration ||
              (config.isAuthRefreshOwnerCurrent && !config.isAuthRefreshOwnerCurrent(owner))
            ) {
              return response;
            }

            // Retry the request with new token
            const headers = new Headers(request.headers);
            headers.set('Authorization', `Bearer ${newToken}`);
            headers.set('X-Token-Refreshed', 'true');

            return ky(new Request(request, { headers }), options);
          } catch (refreshError) {
            logger.error('[ApiClient] Token refresh failed', {
              error: refreshError instanceof Error ? refreshError.message : String(refreshError),
            });
            return response;
          }
        },

        // Log response
        async (request, _options, response) => {
          if (!enableLogging) return response;

          const startTime = request.headers.get('X-Request-Start');
          const duration = startTime ? Date.now() - parseInt(startTime, 10) : 0;

          logger.debug('[ApiClient] Response', {
            status: response.status,
            url: request.url,
            correlationId: request.headers.get('X-Correlation-Id'),
            duration: `${duration}ms`,
          });

          return response;
        },
      ],

      beforeError: [
        // Transform errors to ApiError
        async (error) => {
          // Respect the per-request opt-out: some callers handle failures
          // locally (e.g. probing an optional resource that may legitimately
          // 404) and don't want the failure routed through the global error
          // handler. The ApiError is still transformed and thrown below.
          const requestOptions = (error as unknown as { options?: RequestOptions }).options;
          const suppressGlobalError = requestOptions?.suppressGlobalError === true;
          const notifyGlobalError = (apiError: ApiError) => {
            const expected = requestOptions?.expectedStatuses?.includes(apiError.status) === true;
            if (!suppressGlobalError && !expected) {
              clientConfig?.onError?.(apiError);
            }
          };

          // Handle timeout
          if (error instanceof TimeoutError) {
            throw ApiError.fromTimeout(error.request?.url || 'unknown');
          }

          // Handle HTTP errors
          if (error instanceof HTTPError) {
            const response = error.response;
            const correlationId =
              response.headers.get('X-Correlation-Id') ||
              error.request?.headers?.get('X-Correlation-Id') ||
              'unknown';

            try {
              const body = (await response.json()) as ApiErrorResponseBody;

              const normalizedBody = normalizeHttpErrorBody(body, response.status, correlationId);

              // Parse rate limit headers if present
              let rateLimit: RateLimitInfo | undefined;
              if (response.status === 429) {
                const retryAfter = response.headers.get('Retry-After');
                const limit = response.headers.get('X-RateLimit-Limit');
                const remaining = response.headers.get('X-RateLimit-Remaining');
                const reset = response.headers.get('X-RateLimit-Reset');

                if (retryAfter && limit && remaining && reset) {
                  rateLimit = {
                    retryAfter: parseInt(retryAfter, 10),
                    limit: parseInt(limit, 10),
                    remaining: parseInt(remaining, 10),
                    resetTime: parseInt(reset, 10),
                  };
                }
              }

              const apiError = new ApiError(normalizedBody, { rateLimit });

              // Call global error handler (unless suppressed for this request)
              notifyGlobalError(apiError);

              throw apiError;
            } catch (parseError) {
              // If already an ApiError, rethrow
              if (parseError instanceof ApiError) {
                throw parseError;
              }

              // Fallback for non-JSON responses
              const apiError = new ApiError({
                status: response.status,
                error: {
                  code: 'UNKNOWN_ERROR',
                  message: error.message || `HTTP ${response.status} error`,
                  correlationId,
                  timestamp: new Date().toISOString(),
                },
              });

              notifyGlobalError(apiError);
              throw apiError;
            }
          }

          // Handle network errors (e.g., fetch failures, CORS issues)
          // Cast to unknown first since ky narrows the type after HTTPError check
          const unknownError = error as unknown;
          if (
            unknownError instanceof Error &&
            unknownError.name === 'TypeError' &&
            unknownError.message.includes('fetch')
          ) {
            const apiError = ApiError.fromNetworkError(unknownError);
            notifyGlobalError(apiError);
            throw apiError;
          }

          throw error;
        },
      ],
    },
  });

  logger.info('[ApiClient] Initialized', { baseUrl: config.baseUrl });
}

/**
 * Coordinate token refresh within one API-client generation.
 */
async function coordinateTokenRefresh(
  config: ApiClientConfig,
  generation: number
): Promise<{ token: string; owner: unknown }> {
  const owner = config.captureAuthRefreshOwner?.();
  if (
    refreshFlight?.generation === generation &&
    (!config.isAuthRefreshOwnerCurrent || config.isAuthRefreshOwnerCurrent(refreshFlight.owner))
  ) {
    return { token: await refreshFlight.promise, owner: refreshFlight.owner };
  }

  const promise = config
    .refreshTokens()
    .catch((error) => {
      if (
        generation === clientGeneration &&
        (!config.isAuthRefreshOwnerCurrent || config.isAuthRefreshOwnerCurrent(owner))
      ) {
        config.onAuthFailure(owner);
      }
      throw error;
    })
    .finally(() => {
      if (refreshFlight?.promise === promise) refreshFlight = null;
    });

  refreshFlight = { generation, owner, promise };
  return { token: await promise, owner };
}

/**
 * Get the initialized API client instance.
 *
 * @throws Error if client not initialized
 */
export function getApiClient(): KyInstance {
  if (!clientInstance) {
    throw new Error('[ApiClient] Not initialized. Call initializeApiClient() at app startup.');
  }
  return clientInstance;
}

/**
 * Reset the API client (useful for testing).
 */
export function resetApiClient(): void {
  clientInstance = null;
  clientConfig = null;
  clientGeneration += 1;
  refreshFlight = null;
}

/**
 * Check if the API client is initialized.
 */
export function isApiClientInitialized(): boolean {
  return clientInstance !== null;
}

/**
 * The base every API request is made against (`/v1`, or `VITE_API_BASE_URL`), or `null`
 * before the client is initialized. For consumers that make requests the client does
 * not — e.g. a media player fetching an API-served playlist — and must resolve an
 * API-relative URL, or recognise one, exactly as the client would.
 */
export function getApiBaseUrl(): string | null {
  return clientConfig?.baseUrl ?? null;
}

/**
 * The viewer's current access token, as the client would attach it, or `null`.
 *
 * Only for a request that goes to the API itself but cannot go through the client (a
 * player's playlist loader). Never attach it to a URL outside the API base: presigned
 * media URLs carry their own authorization, and a bearer token sent to a third-party
 * store is a leaked credential.
 */
export async function getApiAccessToken(): Promise<string | null> {
  if (!clientConfig) return null;
  try {
    return await clientConfig.getAccessToken();
  } catch (error) {
    logger.warn('[ApiClient] Failed to get access token', {
      error: error instanceof Error ? error.message : String(error),
    });
    return null;
  }
}

// Convenience API Object

/**
 * Convenience object for making API requests.
 *
 * @example
 * ```ts
 * // GET request
 * const assets = await api.get<Asset[]>('/assets', {
 *   searchParams: { status: 'active' }
 * });
 *
 * // POST request
 * const created = await api.post<Asset>('/assets', {
 *   name: 'My Asset',
 *   type: 'video'
 * });
 *
 * // PATCH request
 * const updated = await api.patch<Asset>(`/assets/${id}`, {
 *   name: 'Updated Name'
 * });
 *
 * // DELETE request
 * await api.delete(`/collections/${id}`);
 * ```
 */
export const api = {
  /**
   * Make a GET request
   */
  get: <T>(url: string, options?: RequestOptions): Promise<T> =>
    getApiClient().get(url, options).json<T>(),

  /**
   * Make a POST request with JSON body
   */
  post: <T>(url: string, json?: unknown, options?: RequestOptions): Promise<T> =>
    getApiClient()
      .post(url, { json, ...options })
      .json<T>(),

  /**
   * Make a PUT request with JSON body
   */
  put: <T>(url: string, json?: unknown, options?: RequestOptions): Promise<T> =>
    getApiClient()
      .put(url, { json, ...options })
      .json<T>(),

  /**
   * Make a PATCH request with JSON body
   */
  patch: <T>(url: string, json?: unknown, options?: RequestOptions): Promise<T> =>
    getApiClient()
      .patch(url, { json, ...options })
      .json<T>(),

  /**
   * Make a DELETE request, optionally with a JSON body (same signature shape
   * as post/put/patch). Two-phase destructive contracts (e.g. connector
   * delete's `confirm` + disposition `mode`) carry their parameters in the
   * DELETE body.
   * Handles 204 No Content responses gracefully (no JSON parsing).
   */
  delete: <T = void>(url: string, json?: unknown, options?: RequestOptions): Promise<T> => {
    const promise = getApiClient().delete(url, json === undefined ? options : { json, ...options });
    return promise.then(async (response) => {
      if (response.status === 204 || response.headers.get('content-length') === '0') {
        return undefined as T;
      }
      return response.json<T>();
    });
  },

  /**
   * Make a HEAD request (returns headers only)
   */
  head: (url: string, options?: RequestOptions): Promise<Headers> =>
    getApiClient()
      .head(url, options)
      .then((r) => r.headers),

  /**
   * Get the raw Ky instance for advanced use cases
   */
  raw: (): KyInstance => getApiClient(),
};

// Type-safe Response Helpers

/**
 * Extract data from standard API response wrapper
 */
export function unwrapResponse<T>(response: { data: T }): T {
  return response.data;
}

/**
 * Extract data array from list response
 */
export function unwrapListResponse<T>(response: { data: { items: T[] } }): T[] {
  return response.data.items;
}
