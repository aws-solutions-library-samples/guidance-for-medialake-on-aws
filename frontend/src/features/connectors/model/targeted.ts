import { ApiError } from '@/shared/api';

/** The service's own error code, read without narrowing it to the client's known codes. */
function codeOf(error: unknown): string {
  return ApiError.fromUnknown(error).code as string;
}

/**
 * The connectors that copy into a connector, when deleting it was refused with
 * `CONNECTOR_TARGETED` (409, `details: [{connectorId}]`); null for any other failure.
 */
export function targetedBy(error: unknown): string[] | null {
  if (codeOf(error) !== 'CONNECTOR_TARGETED') return null;
  const details: unknown = ApiError.fromUnknown(error).details;
  if (!Array.isArray(details)) return [];
  return details.flatMap((entry) =>
    entry && typeof (entry as { connectorId?: unknown }).connectorId === 'string'
      ? [(entry as { connectorId: string }).connectorId]
      : []
  );
}

/**
 * Whether a delete answered "still cleaning up" (409 `CLEANUP_IN_PROGRESS`): the worker of
 * a type declaring `cleanup` is sweeping its state. Not a failure: the same delete is sent
 * again until it succeeds or answers something else.
 */
export function isCleanupInProgress(error: unknown): boolean {
  return codeOf(error) === 'CLEANUP_IN_PROGRESS';
}

/** The platform's own codes for a worker that could not be asked or did not answer. */
const WORKER_FAILURE_CODES = new Set([
  'WORKER_FAILED',
  'WORKER_RESPONSE_INVALID',
  'WORKER_THROTTLED',
  'WORKER_UNAVAILABLE',
  'WORKER_TIMEOUT',
  'WORKER_UNREACHABLE',
]);

/** The words the route puts in every refusal that wraps the worker's own failure. */
const CLEANUP_FAILED_TEXT = 'could not be prepared for deletion';

/** `details[].reason` of a delete refused because the worker's clean-up failed. */
const CLEANUP_FAILED_REASON = 'CLEANUP_FAILED';

/**
 * Whether a delete was refused because the worker's clean-up failed (the route answers the
 * worker's own status and code, with a message saying the connector "could not be prepared
 * for deletion"). Nothing was deleted; who holds `connectors:manage` can force it.
 */
export function isCleanupFailure(error: unknown): boolean {
  const failure = ApiError.fromUnknown(error);
  if (isCleanupInProgress(error) || targetedBy(error)) return false;
  // The route marks the refusal with `details[].reason` CLEANUP_FAILED; the code and the
  // message are read too, for an answer from a platform that does not mark it yet.
  const details: unknown = failure.details;
  if (
    Array.isArray(details) &&
    details.some(
      (entry) =>
        typeof entry === 'object' &&
        entry !== null &&
        (entry as Record<string, unknown>).reason === CLEANUP_FAILED_REASON
    )
  ) {
    return true;
  }
  return (
    WORKER_FAILURE_CODES.has(failure.code as string) ||
    (failure.message ?? '').includes(CLEANUP_FAILED_TEXT)
  );
}

/** Whether a request was refused for want of a right (403). */
export function isForbidden(error: unknown): boolean {
  return ApiError.fromUnknown(error).status === 403;
}

/** What a forced delete answered: what may remain outside the platform and what is pending. */
export interface ForcedDeleteOutcome {
  mayRemain: { kind: string; message: string }[];
  rowsPending: boolean;
}

/** Read a forced delete's answer; anything not well formed is "nothing listed", never invented. */
export function parseForcedDelete(raw: unknown): ForcedDeleteOutcome {
  const value = typeof raw === 'object' && raw !== null ? (raw as Record<string, unknown>) : {};
  const list = Array.isArray(value.mayRemain) ? value.mayRemain : [];
  return {
    rowsPending: value.rowsPending === true,
    mayRemain: list.flatMap((entry) => {
      const item = (entry ?? {}) as { kind?: unknown; message?: unknown };
      return typeof item.kind === 'string'
        ? [{ kind: item.kind, message: typeof item.message === 'string' ? item.message : '' }]
        : [];
    }),
  };
}

/** How often a delete is sent again while the connector cleans up. */
export const CLEANUP_RETRY_MS = 5_000;
/** How long the dialog keeps sending it before saying the cleanup did not finish. */
export const CLEANUP_GIVE_UP_MS = 10 * 60 * 1000;
