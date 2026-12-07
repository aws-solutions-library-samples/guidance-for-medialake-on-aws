/**
 * Pure helpers for capability-aware inline metadata editing.
 *
 * Keeps the field-level error extraction and the candidate-outcome
 * interpretation out of the React component so they can be unit-tested without
 * rendering. No React imports.
 */

import { ApiError, API_ERROR_CODES } from '@/shared/api';
import type { MetadataWriteResult } from '../../../api/metadata';

/**
 * Extract the field-level message for a single `namespace.field` from a rejected
 * write, or `null` when the error is not a field-level 422 for this field.
 *
 * The 422 `ASSET_VALIDATION_FAILED` body carries `validationErrors[]` with
 * `field` as either the bare field name or a dotted `namespace.field` path — we
 * match both. A 403 (grant denial) is NOT a field error; the caller surfaces
 * its message separately.
 */
export function fieldErrorMessage(error: unknown, namespace: string, field: string): string | null {
  if (!ApiError.isApiError(error)) return null;
  const errors = error.validationErrors;
  if (!errors?.length) return null;
  const dotted = `${namespace}.${field}`;
  const match = errors.find((e) => e.field === dotted || e.field === field);
  return match?.message ?? null;
}

/** Whether a rejected write is a grant denial (403 FORBIDDEN). */
export function isForbidden(error: unknown): boolean {
  return ApiError.isApiError(error) && error.code === API_ERROR_CODES.FORBIDDEN;
}

/**
 * The grant-denial message to surface for a 403, falling back to a generic
 * label when the body carried none.
 */
export function forbiddenMessage(error: unknown, fallback: string): string {
  if (ApiError.isApiError(error) && error.message) return error.message;
  return fallback;
}

/**
 * Interpret a successful patch's `results[]` for a namespace: did the write land
 * as a `candidate` (parked, pending review) rather than `production`?
 *
 * Drives the "saved as candidate — pending review" toast per the ratified
 * gated-write feedback default. A missing/empty result set is treated as a
 * plain success (no candidate outcome).
 */
export function landedAsCandidate(
  results: MetadataWriteResult[] | undefined,
  namespace: string
): boolean {
  const result = results?.find((r) => r.namespace === namespace);
  return result?.state === 'candidate';
}
