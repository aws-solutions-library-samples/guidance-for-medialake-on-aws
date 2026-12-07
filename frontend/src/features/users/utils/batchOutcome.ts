/**
 * Turn a bulk user operation's result into the one toast the admin sees.
 *
 * The bulk endpoints answer 200 even when some or all users fail, with a
 * per-user reason code. The list used to toast "N users enabled" for any 200,
 * so a batch where every user was refused still read as a success.
 */
import type { BatchResult } from '../types/users.types';

export type BatchOutcomeLevel = 'success' | 'warning' | 'error';

export interface BatchOutcome {
  level: BatchOutcomeLevel;
  /** i18n key under USERS.BULK. */
  key: string;
  values: Record<string, number | string>;
}

/** Reason codes the users API returns that have their own message. */
const KNOWN_REASONS = new Set([
  'USER_NOT_FOUND',
  'MULTI_TENANT_IDENTITY',
  'SELF_TARGET',
  'INVALID_STATE',
  'SERVICE_UNAVAILABLE',
]);

/** The most frequent failure reason, mapped to an i18n key suffix. */
function dominantReason(result: BatchResult): string {
  const counts = new Map<string, number>();
  for (const row of result.results) {
    if (row.status !== 'error') continue;
    const reason = row.error?.reason ?? '';
    const key = KNOWN_REASONS.has(reason) ? reason : 'OTHER';
    counts.set(key, (counts.get(key) ?? 0) + 1);
  }
  let best = 'OTHER';
  let bestCount = 0;
  for (const [key, count] of counts) {
    if (count > bestCount) {
      best = key;
      bestCount = count;
    }
  }
  return best;
}

export function batchOutcome(result: BatchResult, successKey: string): BatchOutcome {
  if (result.failed === 0) {
    return { level: 'success', key: successKey, values: { count: result.successful } };
  }
  const reason = dominantReason(result);
  if (result.successful === 0) {
    return {
      level: 'error',
      key: 'USERS.BULK.ALL_FAILED',
      values: { count: result.failed, reason: `USERS.BULK.REASON.${reason}` },
    };
  }
  return {
    level: 'warning',
    key: 'USERS.BULK.PARTIAL',
    values: {
      successful: result.successful,
      failed: result.failed,
      total: result.total,
      reason: `USERS.BULK.REASON.${reason}`,
    },
  };
}
