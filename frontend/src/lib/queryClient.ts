import { QueryClient, isCancelledError } from '@tanstack/react-query';
import { logger } from '@/utils/logger';
import { ApiError } from '@/shared/api/errors';

/**
 * React Query Client Configuration
 *
 * Optimized for performance with:
 * - 5 minute stale time (data considered fresh for 5 minutes)
 * - 10 minute garbage collection time
 * - Disabled refetch on window focus (can be enabled per-query)
 * - Integrated logging for retries and errors
 *
 * TanStack Query uses the authenticated Ky instance.
 */

/** Maximum number of automatic retries for a failing query. */
export const MAX_QUERY_RETRIES = 3;

/**
 * Decide whether React Query should retry a failed query.
 *
 * Client (4xx) errors — except 429 (rate limit) — are never retried: they will
 * not resolve on retry and would otherwise flood the app with requests and logs
 * (e.g. the GET /v1/tenants/default 404 storm). Server (5xx), rate-limit (429),
 * network, and unknown errors are retried up to {@link MAX_QUERY_RETRIES} times.
 */
export function shouldRetryQuery(failureCount: number, error: unknown): boolean {
  if (
    ApiError.isApiError(error) &&
    error.status >= 400 &&
    error.status < 500 &&
    error.status !== 429
  ) {
    return false;
  }

  if (failureCount >= MAX_QUERY_RETRIES) {
    return false;
  }

  logger.warn('Query retry', {
    failureCount,
    status: ApiError.isApiError(error) ? error.status : undefined,
    error: error instanceof Error ? error.message : String(error),
  });
  return true;
}

/**
 * Decide whether React Query should retry a failed mutation.
 *
 * A mutation changes something, so a retry is a second submission. A client
 * (4xx) answer, 429 included, is the server refusing this request: resending it
 * gets the same answer and can do harm — a wrong current password counted twice
 * toward the account lockout, a second create. Network and 5xx failures are
 * retried once, as before.
 */
export function shouldRetryMutation(failureCount: number, error: unknown): boolean {
  if (ApiError.isApiError(error) && error.status >= 400 && error.status < 500) {
    return false;
  }
  return failureCount < 1;
}

/**
 * Default query client options
 */
const defaultQueryClientOptions = {
  queries: {
    // Data is considered fresh for 5 minutes
    staleTime: 5 * 60 * 1000,

    // Unused data is garbage collected after 10 minutes
    gcTime: 10 * 60 * 1000,

    // Disable automatic refetch on window focus (enable per-query if needed)
    refetchOnWindowFocus: false,

    // Retry transient failures only; never retry non-retryable 4xx (see shouldRetryQuery)
    retry: shouldRetryQuery,

    // Retry delay increases exponentially
    retryDelay: (attemptIndex: number) => Math.min(1000 * 2 ** attemptIndex, 30000),
  },
  mutations: {
    // Retry a failed mutation once, never after a 4xx (see shouldRetryMutation)
    retry: shouldRetryMutation,
    // Log mutation errors. Never the variables: they carry what the user typed,
    // passwords and reset codes included.
    onError: (error: unknown) => {
      logger.error('Mutation failed', {
        error: error instanceof Error ? error.message : String(error),
        status: ApiError.isApiError(error) ? error.status : undefined,
      });
    },
  },
};

/**
 * Create a new QueryClient instance with default options and error logging
 */
export function createQueryClient(): QueryClient {
  const client = new QueryClient({
    defaultOptions: defaultQueryClientOptions,
  });

  // Subscribe to query cache errors
  client.getQueryCache().subscribe((event) => {
    // A cancelled fetch (a tenant switch, sign-in or an unmount aborting it) is not a failure.
    if (
      event.type === 'updated' &&
      event.query.state.status === 'error' &&
      !isCancelledError(event.query.state.error)
    ) {
      logger.error('Query cache error', {
        queryKey: JSON.stringify(event.query.queryKey).slice(0, 100),
        error:
          event.query.state.error instanceof Error
            ? event.query.state.error.message
            : String(event.query.state.error),
      });
    }
  });

  return client;
}

/**
 * Global query client instance
 * Used by the application for all data fetching via TanStack Query
 */
export const queryClient = createQueryClient();

/**
 * Clear all cached queries from the query client
 *
 * Used during sign-out to ensure no stale data from previous sessions
 * remains in the cache.
 *
 * Sign-out Cleanup
 *
 * @param client - The QueryClient instance to clear (defaults to global queryClient)
 */
export function clearQueryCache(client: QueryClient = queryClient): void {
  // Remove all queries from the cache
  client.clear();
}

/**
 * Invalidate and remove all queries from the cache
 *
 * This is a more aggressive cache clearing that also cancels any in-flight queries.
 * Used during login to ensure no data from previous sessions is preserved.
 *
 * Login Clears Previous Cache
 *
 * @param client - The QueryClient instance to clear (defaults to global queryClient)
 */
export async function invalidateAndClearCache(client: QueryClient = queryClient): Promise<void> {
  // Cancel all in-flight queries
  await client.cancelQueries();

  // Remove all queries from the cache
  client.clear();
}

/**
 * Get the count of cached queries
 *
 * Useful for testing to verify cache state
 *
 * @param client - The QueryClient instance to check (defaults to global queryClient)
 * @returns The number of queries in the cache
 */
export function getCacheSize(client: QueryClient = queryClient): number {
  return client.getQueryCache().getAll().length;
}
