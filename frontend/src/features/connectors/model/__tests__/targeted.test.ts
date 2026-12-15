import { describe, expect, it } from 'vitest';
import { ApiError } from '@/shared/api';
import { isCleanupFailure, isForbidden, parseForcedDelete } from '../targeted';

const refusal = (status: number, code: string, message = 'm') =>
  new ApiError({
    status,
    error: { code: code as never, message, correlationId: 'c', timestamp: '2026-12-09T00:00:00Z' },
  });

describe('isCleanupFailure', () => {
  it.each(['WORKER_FAILED', 'WORKER_TIMEOUT', 'WORKER_UNAVAILABLE', 'WORKER_RESPONSE_INVALID'])(
    'is true for the platform code %s',
    (code) => {
      expect(isCleanupFailure(refusal(502, code))).toBe(true);
    }
  );

  it('is true for any worker code the route marks with reason CLEANUP_FAILED', () => {
    const error = new ApiError({
      status: 409,
      error: {
        code: 'BOX_SIGN_IN_LOST' as never,
        message: 'any wording',
        correlationId: 'c',
        timestamp: '2026-12-09T00:00:00Z',
        details: [{ reason: 'CLEANUP_FAILED' }],
      } as never,
    });
    expect(isCleanupFailure(error)).toBe(true);
  });

  it("is true for a worker's own code wrapped in the route's message", () => {
    const error = refusal(
      409,
      'BOX_SIGN_IN_LOST',
      'The connector could not be prepared for deletion (x). Nothing was deleted; try again.'
    );
    expect(isCleanupFailure(error)).toBe(true);
  });

  it.each([
    ['CLEANUP_IN_PROGRESS', 409],
    ['CONNECTOR_TARGETED', 409],
    ['FORBIDDEN', 403],
    ['CONNECTOR_PROVISIONING', 409],
  ])('is false for %s', (code, status) => {
    expect(isCleanupFailure(refusal(status, code))).toBe(false);
  });

  it('is false for an error that is not an API refusal', () => {
    expect(isCleanupFailure(new Error('boom'))).toBe(false);
  });
});

describe('isForbidden', () => {
  it('reads a 403', () => {
    expect(isForbidden(refusal(403, 'FORBIDDEN'))).toBe(true);
    expect(isForbidden(refusal(409, 'X'))).toBe(false);
  });
});

describe('parseForcedDelete', () => {
  it('reads what may remain and the pending rows', () => {
    expect(
      parseForcedDelete({
        rowsPending: true,
        mayRemain: [{ kind: 'source_webhooks', message: 'm' }, { nope: 1 }, null],
      })
    ).toEqual({ rowsPending: true, mayRemain: [{ kind: 'source_webhooks', message: 'm' }] });
  });

  it.each([undefined, null, 'x', {}])('lists nothing for %j', (raw) => {
    expect(parseForcedDelete(raw)).toEqual({ rowsPending: false, mayRemain: [] });
  });
});
