/**
 * Why a delete was refused, in the user's language.
 *
 * Both delete routes report a refusal as DATA — a machine `code` and, for a lifecycle
 * refusal, the asset's `status` — beside an English `message`. This turns that into a
 * sentence: the code and status pick a translated message; the server's English is used
 * only for a code this client does not know, so a new server reason still says something
 * specific rather than a bare "could not delete".
 *
 * Pure (takes `t`), so the single-delete toast, the bulk summary and tests share it.
 */

import { ApiError } from '@/shared/api';

/** The reason fields a refusal can carry, from either route. */
export interface DeleteRefusal {
  code?: string;
  /** The asset's lifecycle state that blocked the delete (`INVALID_STATE`). */
  status?: string;
  /** Server English, used only when the code is not one this client knows. */
  message?: string;
  /** HTTP status of a single-route failure; absent for a bulk result. */
  httpStatus?: number;
}

type Translate = (key: string, options?: Record<string, unknown>) => string;

/** Lifecycle statuses with a translated label (`CARD_ACTIONS.ASSET_STATUS.*`). */
const KNOWN_STATUSES = new Set([
  'draft',
  'uploading',
  'processing',
  'staged',
  'active',
  'published',
  'in_review',
  'approved',
  'quarantined',
  'archived',
  'deleted',
  'trashed',
  'purging',
  'error',
]);

/** Read the refusal fields off a failed single-delete request. */
export function refusalFromError(error: unknown): DeleteRefusal {
  if (!ApiError.isApiError(error)) return {};
  // The lifecycle routes name the blocking state `state`; older responses said `status`.
  const details = (error.details ?? {}) as { status?: unknown; state?: unknown };
  const blocking = details.state ?? details.status;
  return {
    code: String(error.code),
    status: typeof blocking === 'string' ? blocking : undefined,
    message: error.message,
    httpStatus: error.status,
  };
}

function statusLabel(t: Translate, status: string): string {
  return KNOWN_STATUSES.has(status)
    ? t(`CARD_ACTIONS.ASSET_STATUS.${status.toUpperCase()}`)
    : status.replace(/_/g, ' ');
}

/** One sentence saying why this asset could not be deleted. */
export function describeDeleteRefusal(t: Translate, refusal: DeleteRefusal): string {
  switch (refusal.code) {
    case 'INVALID_STATE':
    case 'ASSET_NOT_DELETABLE':
      return refusal.status
        ? t('CARD_ACTIONS.DELETE_NOT_DELETABLE', { status: statusLabel(t, refusal.status) })
        : t('CARD_ACTIONS.DELETE_NOT_DELETABLE_GENERIC');
    case 'NOT_FOUND':
      return t('CARD_ACTIONS.DELETE_NOT_FOUND');
    case 'NOT_ATTEMPTED':
      return t('CARD_ACTIONS.DELETE_NOT_ATTEMPTED');
    case 'REVISION_CONFLICT':
      return t('CARD_ACTIONS.DELETE_REVISION_CONFLICT');
    case 'FORBIDDEN':
      return t('CARD_ACTIONS.DELETE_FORBIDDEN');
    default:
      break;
  }
  if (refusal.httpStatus === 403) return t('CARD_ACTIONS.DELETE_FORBIDDEN');
  // A code this client does not know: the server's own words are more specific than a
  // generic line. Skipped for the client's synthetic fallbacks ("HTTP 500 error").
  const message = refusal.message?.trim();
  if (message && !/^HTTP \d{3} error$/.test(message) && refusal.code !== 'INTERNAL_ERROR') {
    return t('CARD_ACTIONS.DELETE_FAILED_REASON', { reason: message });
  }
  return t('CARD_ACTIONS.DELETE_FAILED');
}
