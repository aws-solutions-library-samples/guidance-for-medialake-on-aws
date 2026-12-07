import { describe, expect, it } from 'vitest';
import { ApiError } from '@/shared/api';
import { isGraphTimeout, shouldRetryGraphRead } from '../graph';

const apiError = (status: number, code: string) =>
  new ApiError({ status, error: { code, message: 'x' } } as never);

describe('graph read retries', () => {
  it('does not retry a timeout, which would rerun the most expensive read three times', () => {
    expect(shouldRetryGraphRead(0, apiError(504, 'TIMEOUT'))).toBe(false);
    expect(shouldRetryGraphRead(0, apiError(408, 'TIMEOUT'))).toBe(false);
    expect(shouldRetryGraphRead(0, apiError(502, 'UPSTREAM_TIMEOUT'))).toBe(false);
  });

  it('retries other server failures as every query does', () => {
    expect(shouldRetryGraphRead(0, apiError(503, 'SERVICE_UNAVAILABLE'))).toBe(true);
    expect(shouldRetryGraphRead(0, new Error('network'))).toBe(true);
    expect(shouldRetryGraphRead(0, apiError(400, 'BAD_REQUEST'))).toBe(false);
  });

  it("keeps the client's own policy for other failures", () => {
    expect(shouldRetryGraphRead(0, new Error('network'), false)).toBe(false);
    expect(shouldRetryGraphRead(1, new Error('network'), 2)).toBe(true);
    expect(shouldRetryGraphRead(2, new Error('network'), 2)).toBe(false);
  });

  it('recognises a timeout only from an API error', () => {
    expect(isGraphTimeout(apiError(504, 'UNKNOWN_ERROR'))).toBe(true);
    expect(isGraphTimeout(new Error('504'))).toBe(false);
    expect(isGraphTimeout(undefined)).toBe(false);
  });
});
