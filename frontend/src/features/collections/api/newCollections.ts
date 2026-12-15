/**
 * Collections this client has just created.
 *
 * The authorization projection that lets a creator read their own new collection catches up a
 * moment after the create answers (about a second, up to a few). Reads in that window are
 * refused with 403 (or 404 for the parts under it). The server may not fall back to a direct
 * read, so the client covers the gap: the create response is the collection's data, and a read
 * of an id this client created within the last `SETTING_UP_WINDOW_MS` is retried with a short
 * backoff instead of being shown as an error.
 *
 * Only an id created by this client qualifies. Any other refusal is real and is not retried.
 */

import { ApiError } from '@/shared/api';

/** How long after a create a refused read counts as "still setting up". */
export const SETTING_UP_WINDOW_MS = 10_000;

const created = new Map<string, number>();

export function markCollectionCreated(collectionId: string, now: number = Date.now()): void {
  created.set(collectionId, now);
}

/** Whether `collectionId` was created by this client within the window. */
export function isSettingUp(
  collectionId: string | null | undefined,
  now: number = Date.now()
): boolean {
  if (!collectionId) return false;
  const at = created.get(collectionId);
  if (at === undefined) return false;
  if (now - at > SETTING_UP_WINDOW_MS) {
    created.delete(collectionId);
    return false;
  }
  return true;
}

/** Test seam: forget every create. */
export function clearCreatedCollections(): void {
  created.clear();
}

const isRefusal = (error: unknown): boolean =>
  ApiError.isApiError(error) && (error.status === 403 || error.status === 404);

/**
 * A `retry` function for reads of one collection: a refusal of a collection that is still
 * setting up is retried until the window closes; everything else follows `fallback`.
 */
export function retryWhileSettingUp(
  collectionId: string | null | undefined,
  fallback: (failureCount: number, error: ApiError) => boolean
): (failureCount: number, error: ApiError) => boolean {
  return (failureCount, error) =>
    isRefusal(error) && isSettingUp(collectionId) ? true : fallback(failureCount, error);
}

/** Short backoff while setting up: 0.5 s, 1 s, then every 1.5 s. */
export function settingUpDelay(attempt: number): number {
  return Math.min(500 * (attempt + 1), 1500);
}
