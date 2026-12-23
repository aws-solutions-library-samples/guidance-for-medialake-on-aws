/**
 * Query client retry-policy tests.
 *
 * Regression for the tenant 404 retry storm (GET /v1/tenants/default): the
 * global React Query retry predicate must NOT retry client (4xx) errors — they
 * never resolve on retry and previously flooded the app with requests + logs.
 */
import { CancelledError } from '@tanstack/react-query';
import { describe, it, expect, vi } from 'vitest';
import { ApiError } from '@/shared/api';
import { logger } from '@/utils/logger';
import {
  createQueryClient,
  shouldRetryMutation,
  shouldRetryQuery,
  MAX_QUERY_RETRIES,
} from '../queryClient';

function apiError(status: number, code = 'ERROR'): ApiError {
  return new ApiError({
    status,
    error: {
      code,
      message: `status ${status}`,
      correlationId: 'test-correlation-id',
      timestamp: new Date().toISOString(),
    },
  });
}

describe('shouldRetryQuery', () => {
  it('does not retry 404 (not found) — prevents the tenant 404 storm', () => {
    expect(shouldRetryQuery(0, apiError(404, 'NOT_FOUND'))).toBe(false);
    expect(shouldRetryQuery(2, apiError(404, 'NOT_FOUND'))).toBe(false);
  });

  it('does not retry other 4xx client errors (400/401/403)', () => {
    expect(shouldRetryQuery(0, apiError(400, 'VALIDATION_ERROR'))).toBe(false);
    expect(shouldRetryQuery(0, apiError(401, 'UNAUTHORIZED'))).toBe(false);
    expect(shouldRetryQuery(0, apiError(403, 'FORBIDDEN'))).toBe(false);
  });

  it('retries 5xx server errors up to the cap', () => {
    expect(shouldRetryQuery(0, apiError(500))).toBe(true);
    expect(shouldRetryQuery(MAX_QUERY_RETRIES - 1, apiError(503))).toBe(true);
    expect(shouldRetryQuery(MAX_QUERY_RETRIES, apiError(500))).toBe(false);
  });

  it('retries 429 (rate limit) since it is transient', () => {
    expect(shouldRetryQuery(0, apiError(429, 'RATE_LIMITED'))).toBe(true);
  });

  it('retries non-ApiError (network/unknown) errors up to the cap', () => {
    expect(shouldRetryQuery(0, new Error('network down'))).toBe(true);
    expect(shouldRetryQuery(MAX_QUERY_RETRIES, new Error('network down'))).toBe(false);
  });
});

describe('shouldRetryMutation', () => {
  it('never resends a mutation the server refused (4xx, 429 included)', () => {
    for (const status of [400, 401, 403, 404, 409, 422, 429]) {
      expect(shouldRetryMutation(0, apiError(status))).toBe(false);
    }
  });

  it('retries a 5xx or network failure once', () => {
    expect(shouldRetryMutation(0, apiError(503))).toBe(true);
    expect(shouldRetryMutation(1, apiError(503))).toBe(false);
    expect(shouldRetryMutation(0, new Error('network down'))).toBe(true);
    expect(shouldRetryMutation(1, new Error('network down'))).toBe(false);
  });
});

describe('mutation error logging', () => {
  it('logs the failure without the variables', async () => {
    const error = vi.spyOn(logger, 'error').mockImplementation(() => {});
    const client = createQueryClient();
    const mutation = client.getMutationCache().build(client, {
      mutationFn: () => Promise.reject(apiError(400, 'INVALID_CURRENT_PASSWORD')),
    });
    await mutation
      .execute({ currentPassword: 'secret-current', newPassword: 'secret-new' })
      .catch(() => {});
    const logged = JSON.stringify(error.mock.calls);
    expect(error).toHaveBeenCalledWith('Mutation failed', expect.objectContaining({ status: 400 }));
    expect(logged).not.toContain('secret-current');
    expect(logged).not.toContain('secret-new');
    error.mockRestore();
  });
});

describe('query error logging', () => {
  it('logs a failed query', async () => {
    const error = vi.spyOn(logger, 'error').mockImplementation(() => {});
    const client = createQueryClient();
    await client
      .fetchQuery({ queryKey: ['x'], queryFn: () => Promise.reject(apiError(500)), retry: false })
      .catch(() => {});
    expect(error).toHaveBeenCalledWith('Query cache error', expect.anything());
    error.mockRestore();
  });

  it('does not log a query that was cancelled: that is not a failure', async () => {
    const error = vi.spyOn(logger, 'error').mockImplementation(() => {});
    const client = createQueryClient();
    const pending = client
      .fetchQuery({
        queryKey: ['y'],
        queryFn: ({ signal }) =>
          new Promise((_, reject) =>
            signal.addEventListener('abort', () => reject(new Error('x')))
          ),
        retry: false,
      })
      .catch(() => {});
    await client.cancelQueries({ queryKey: ['y'] }, { revert: false });
    await pending;
    expect(client.getQueryState(['y'])?.error).toBeInstanceOf(CancelledError);
    expect(error).not.toHaveBeenCalled();
    error.mockRestore();
  });
});
