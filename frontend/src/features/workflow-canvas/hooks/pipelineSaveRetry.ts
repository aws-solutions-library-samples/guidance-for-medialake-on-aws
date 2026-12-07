/**
 * Retry policy for saving a pipeline from the canvas.
 *
 * `PATCH /pipelines/{id}` is conditioned on the record not having changed since
 * the server read it. When a deploy finishes in that window the backend refuses
 * the write with **409 `PIPE_022`** rather than reverting the deploy. The server
 * re-reads the record on every request, so sending the same edit again succeeds
 * immediately — the user should never see that collision.
 *
 * Everything else is not retried: a validation error, a duplicate name
 * (`PIPE_003`) or a 403 fails the same way on every attempt, and retrying it only
 * delays the error the user needs to see. That replaces the app-wide mutation
 * default (`retry: 1` for every error) for these saves.
 */

import { ApiError } from '@/shared/api';

/** Backend code: the pipeline changed after the request read it. */
export const PIPELINE_CHANGED_CONCURRENTLY = 'PIPE_022';

/** One retry is enough: a second consecutive conflict means real contention. */
const MAX_CONFLICT_RETRIES = 1;

/** TanStack Query `retry` predicate — retry once, and only on `PIPE_022`. */
export function retryPipelineSaveOnConflict(failureCount: number, error: unknown): boolean {
  return (
    failureCount < MAX_CONFLICT_RETRIES &&
    ApiError.isApiError(error) &&
    error.status === 409 &&
    // Route-level codes (PIPE_*) are not in the generated ApiErrorCode catalog,
    // which lists only shared_utilities exceptions; the wire value passes through.
    String(error.code) === PIPELINE_CHANGED_CONCURRENTLY
  );
}

/** Mutation options to pass to `useUpdatePipeline` for canvas saves. */
export const pipelineSaveRetryOptions = {
  retry: retryPipelineSaveOnConflict,
  // The conflicting write has already committed when the 409 comes back, so
  // there is nothing to wait for.
  retryDelay: 0,
} as const;
