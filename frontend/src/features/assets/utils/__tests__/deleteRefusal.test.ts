import { describe, expect, it } from 'vitest';
import { ApiError } from '@/shared/api';
import { describeDeleteRefusal, refusalFromError } from '../deleteRefusal';

const t = (key: string, opts?: Record<string, unknown>) =>
  opts ? `${key}${JSON.stringify(opts)}` : key;

function apiError(
  status: number,
  code: string,
  message: string,
  details?: Record<string, unknown>
) {
  return new ApiError({
    status,
    error: { code, message, correlationId: 'c', timestamp: 't', ...(details ? { details } : {}) },
  });
}

describe('describeDeleteRefusal', () => {
  it('names the blocking status, translated', () => {
    expect(describeDeleteRefusal(t, { code: 'ASSET_NOT_DELETABLE', status: 'quarantined' })).toBe(
      'CARD_ACTIONS.DELETE_NOT_DELETABLE{"status":"CARD_ACTIONS.ASSET_STATUS.QUARANTINED"}'
    );
  });

  it('falls back to the raw status for one this client has no label for', () => {
    expect(describeDeleteRefusal(t, { code: 'ASSET_NOT_DELETABLE', status: 'on_hold' })).toBe(
      'CARD_ACTIONS.DELETE_NOT_DELETABLE{"status":"on hold"}'
    );
  });

  it.each([
    [{ code: 'NOT_FOUND' }, 'CARD_ACTIONS.DELETE_NOT_FOUND'],
    [{ code: 'NOT_ATTEMPTED' }, 'CARD_ACTIONS.DELETE_NOT_ATTEMPTED'],
    [{ code: 'FORBIDDEN' }, 'CARD_ACTIONS.DELETE_FORBIDDEN'],
    [{ code: 'UNKNOWN_ERROR', httpStatus: 403 }, 'CARD_ACTIONS.DELETE_FORBIDDEN'],
    [{ code: 'ASSET_NOT_DELETABLE' }, 'CARD_ACTIONS.DELETE_NOT_DELETABLE_GENERIC'],
  ])('maps %o', (refusal, expected) => {
    expect(describeDeleteRefusal(t, refusal)).toBe(expected);
  });

  it("relays the server's words for a code it does not know", () => {
    expect(describeDeleteRefusal(t, { code: 'CONFLICT', message: 'Asset is being edited' })).toBe(
      'CARD_ACTIONS.DELETE_FAILED_REASON{"reason":"Asset is being edited"}'
    );
  });

  it('never relays a synthetic or internal message', () => {
    expect(describeDeleteRefusal(t, { code: 'UNKNOWN_ERROR', message: 'HTTP 500 error' })).toBe(
      'CARD_ACTIONS.DELETE_FAILED'
    );
    expect(describeDeleteRefusal(t, { code: 'INTERNAL_ERROR', message: 'internal error' })).toBe(
      'CARD_ACTIONS.DELETE_FAILED'
    );
    expect(describeDeleteRefusal(t, {})).toBe('CARD_ACTIONS.DELETE_FAILED');
  });
});

describe('refusalFromError', () => {
  it('reads code, blocking status and http status from the single-route envelope', () => {
    const error = apiError(
      400,
      'ASSET_NOT_DELETABLE',
      'Cannot delete asset in quarantined status',
      {
        assetId: 'a1',
        status: 'quarantined',
      }
    );
    expect(refusalFromError(error)).toEqual({
      code: 'ASSET_NOT_DELETABLE',
      status: 'quarantined',
      message: 'Cannot delete asset in quarantined status',
      httpStatus: 400,
    });
  });

  it('is empty for a non-API error', () => {
    expect(refusalFromError(new Error('x'))).toEqual({});
  });
});
