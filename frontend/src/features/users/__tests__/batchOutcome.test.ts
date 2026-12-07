import { describe, expect, it } from 'vitest';

import type { BatchResult } from '../types/users.types';
import { batchOutcome } from '../utils/batchOutcome';

function result(rows: Array<[string, string | null]>): BatchResult {
  const results = rows.map(([userId, reason]) =>
    reason === null
      ? { userId, status: 'success' as const }
      : { userId, status: 'error' as const, error: { reason } }
  );
  const failed = results.filter((r) => r.status === 'error').length;
  return { total: results.length, successful: results.length - failed, failed, results };
}

describe('batchOutcome', () => {
  it('reports success only when nothing failed', () => {
    const outcome = batchOutcome(
      result([
        ['u1', null],
        ['u2', null],
      ]),
      'USERS.BULK.ENABLED'
    );
    expect(outcome).toEqual({ level: 'success', key: 'USERS.BULK.ENABLED', values: { count: 2 } });
  });

  it('a 200 where every user was refused is an error, not a success', () => {
    const outcome = batchOutcome(
      result([
        ['u1', 'MULTI_TENANT_IDENTITY'],
        ['u2', 'MULTI_TENANT_IDENTITY'],
      ]),
      'USERS.BULK.DISABLED'
    );
    expect(outcome.level).toBe('error');
    expect(outcome.key).toBe('USERS.BULK.ALL_FAILED');
    expect(outcome.values).toEqual({
      count: 2,
      reason: 'USERS.BULK.REASON.MULTI_TENANT_IDENTITY',
    });
  });

  it('a mixed result is a warning with both counts and the most common reason', () => {
    const outcome = batchOutcome(
      result([
        ['u1', null],
        ['u2', 'USER_NOT_FOUND'],
        ['u3', 'USER_NOT_FOUND'],
        ['u4', 'SERVICE_UNAVAILABLE'],
      ]),
      'USERS.BULK.DELETED'
    );
    expect(outcome.level).toBe('warning');
    expect(outcome.values).toMatchObject({
      successful: 1,
      failed: 3,
      total: 4,
      reason: 'USERS.BULK.REASON.USER_NOT_FOUND',
    });
  });

  it('unknown reason codes, such as raw AWS codes, map to a generic message', () => {
    const outcome = batchOutcome(
      result([['u1', 'TooManyRequestsException']]),
      'USERS.BULK.ENABLED'
    );
    expect(outcome.values.reason).toBe('USERS.BULK.REASON.OTHER');
  });
});

describe('actionErrorKey', () => {
  it('maps known API codes and falls back for anything else', async () => {
    const { actionErrorKey } = await import('../utils/actionErrorKey');
    const { ApiError } = await import('@/shared/api');
    const apiError = (code: string, status = 409) =>
      new ApiError({
        error: { code, message: 'x', correlationId: 'c', timestamp: 't' },
        status,
      } as never);
    expect(actionErrorKey(apiError('MULTI_TENANT_IDENTITY'))).toBe(
      'USERS.ERRORS.MULTI_TENANT_IDENTITY'
    );
    expect(actionErrorKey(apiError('SELF_TARGET'))).toBe('USERS.ERRORS.SELF_TARGET');
    // Cognito's daily email limit: a create or reset that cannot send its email.
    expect(actionErrorKey(apiError('EMAIL_QUOTA_EXCEEDED', 429))).toBe(
      'USERS.ERRORS.EMAIL_QUOTA_EXCEEDED'
    );
    expect(actionErrorKey(apiError('SOMETHING_NEW', 500))).toBe('USERS.ACTION_FAILED');
    expect(actionErrorKey(new Error('network'))).toBe('USERS.ACTION_FAILED');
  });
});
