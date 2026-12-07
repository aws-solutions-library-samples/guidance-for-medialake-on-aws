/**
 * ApiError Class Tests
 *
 * Tests for the ApiError class and related utilities.
 */

import { describe, it, expect } from 'vitest';
import {
  ApiError,
  API_ERROR_CODES,
  CLIENT_ERROR_CODES,
  STATUS_TO_ERROR_CODE,
  type ApiErrorResponseBody,
} from '../errors';
import { ErrorCode } from '../errorCodes';

describe('ApiError', () => {
  describe('constructor', () => {
    it('creates an error with all properties from response body', () => {
      const response: ApiErrorResponseBody = {
        status: 400,
        error: {
          code: 'VALIDATION_ERROR',
          message: 'Invalid input',
          correlationId: 'test-correlation-id',
          timestamp: '2024-01-01T00:00:00Z',
          field: 'email',
          details: { expected: 'email format' },
        },
      };

      const error = new ApiError(response);

      expect(error.status).toBe(400);
      expect(error.code).toBe('VALIDATION_ERROR');
      expect(error.message).toBe('Invalid input');
      expect(error.correlationId).toBe('test-correlation-id');
      expect(error.timestamp).toBe('2024-01-01T00:00:00Z');
      expect(error.field).toBe('email');
      expect(error.details).toEqual({ expected: 'email format' });
      expect(error.name).toBe('ApiError');
    });

    it('sets isRetryable to true for 5xx errors', () => {
      const error = new ApiError({
        status: 500,
        error: {
          code: 'INTERNAL_ERROR',
          message: 'Server error',
          correlationId: 'test',
          timestamp: '2024-01-01T00:00:00Z',
        },
      });

      expect(error.isRetryable).toBe(true);
    });

    it('sets isRetryable to true for 429 rate limit errors', () => {
      const error = new ApiError({
        status: 429,
        error: {
          code: 'RATE_LIMITED',
          message: 'Too many requests',
          correlationId: 'test',
          timestamp: '2024-01-01T00:00:00Z',
        },
      });

      expect(error.isRetryable).toBe(true);
    });

    it('sets isRetryable to false for 4xx client errors (except 429)', () => {
      const error = new ApiError({
        status: 400,
        error: {
          code: 'VALIDATION_ERROR',
          message: 'Bad request',
          correlationId: 'test',
          timestamp: '2024-01-01T00:00:00Z',
        },
      });

      expect(error.isRetryable).toBe(false);
    });

    it('sets requiresAuth to true for 401 errors', () => {
      const error = new ApiError({
        status: 401,
        error: {
          code: 'INVALID_TOKEN',
          message: 'Token expired',
          correlationId: 'test',
          timestamp: '2024-01-01T00:00:00Z',
        },
      });

      expect(error.requiresAuth).toBe(true);
    });

    it('sets requiresAuth to false for non-auth errors', () => {
      const error = new ApiError({
        status: 403,
        error: {
          code: 'FORBIDDEN',
          message: 'Access denied',
          correlationId: 'test',
          timestamp: '2024-01-01T00:00:00Z',
        },
      });

      expect(error.requiresAuth).toBe(false);
    });

    it('parses rate limit info when provided', () => {
      const error = new ApiError(
        {
          status: 429,
          error: {
            code: 'RATE_LIMITED',
            message: 'Too many requests',
            correlationId: 'test',
            timestamp: '2024-01-01T00:00:00Z',
          },
        },
        {
          rateLimit: {
            limit: 100,
            remaining: 0,
            resetTime: 1704067200,
            retryAfter: 60,
          },
        }
      );

      expect(error.rateLimit).toEqual({
        limit: 100,
        remaining: 0,
        resetTime: 1704067200,
        retryAfter: 60,
      });
    });
  });

  describe('isApiError', () => {
    it('returns true for ApiError instances', () => {
      const error = new ApiError({
        status: 400,
        error: {
          code: 'VALIDATION_ERROR',
          message: 'Invalid',
          correlationId: 'test',
          timestamp: '2024-01-01T00:00:00Z',
        },
      });

      expect(ApiError.isApiError(error)).toBe(true);
    });

    it('returns false for regular Error instances', () => {
      const error = new Error('Regular error');
      expect(ApiError.isApiError(error)).toBe(false);
    });

    it('returns false for null', () => {
      expect(ApiError.isApiError(null)).toBe(false);
    });

    it('returns false for undefined', () => {
      expect(ApiError.isApiError(undefined)).toBe(false);
    });

    it('returns false for plain objects', () => {
      expect(ApiError.isApiError({ code: 'ERROR' })).toBe(false);
    });
  });

  describe('fromNetworkError', () => {
    it('creates an ApiError from a network error', () => {
      const networkError = new TypeError('Failed to fetch');
      const error = ApiError.fromNetworkError(networkError);

      expect(error.status).toBe(0);
      expect(error.code).toBe(API_ERROR_CODES.NETWORK_ERROR);
      expect(error.message).toBe('Failed to fetch');
      expect(error.correlationId).toMatch(/^client-/);
      expect(error.isRetryable).toBe(false);
    });
  });

  describe('fromTimeout', () => {
    it('creates an ApiError from a timeout', () => {
      const error = ApiError.fromTimeout('https://api.example.com/assets');

      expect(error.status).toBe(408);
      expect(error.code).toBe(API_ERROR_CODES.TIMEOUT);
      expect(error.message).toContain('timed out');
      expect(error.correlationId).toMatch(/^client-/);
    });
  });

  describe('fromStatus', () => {
    it('creates an ApiError from HTTP status code', () => {
      const error = ApiError.fromStatus(404, 'Resource not found');

      expect(error.status).toBe(404);
      expect(error.code).toBe(API_ERROR_CODES.NOT_FOUND);
      expect(error.message).toBe('Resource not found');
    });

    it('uses UNKNOWN_ERROR for unmapped status codes', () => {
      const error = ApiError.fromStatus(418);

      expect(error.status).toBe(418);
      expect(error.code).toBe(API_ERROR_CODES.UNKNOWN_ERROR);
    });
  });

  describe('toUserMessage', () => {
    it('returns user-friendly message for validation errors', () => {
      const error = new ApiError({
        status: 400,
        error: {
          code: 'VALIDATION_ERROR',
          message: 'Invalid email format',
          correlationId: 'test',
          timestamp: '2024-01-01T00:00:00Z',
          field: 'email',
        },
      });

      const message = error.toUserMessage();
      expect(message).toContain('email');
      expect(message).toContain('Invalid email format');
    });

    it('returns user-friendly message for not found errors', () => {
      const error = new ApiError({
        status: 404,
        error: {
          code: 'NOT_FOUND',
          message: 'Asset not found',
          correlationId: 'test',
          timestamp: '2024-01-01T00:00:00Z',
        },
      });

      expect(error.toUserMessage()).toContain('not found');
    });

    it('returns user-friendly message for rate limit errors', () => {
      const error = new ApiError(
        {
          status: 429,
          error: {
            code: 'RATE_LIMITED',
            message: 'Too many requests',
            correlationId: 'test',
            timestamp: '2024-01-01T00:00:00Z',
          },
        },
        {
          rateLimit: {
            limit: 100,
            remaining: 0,
            resetTime: 1704067200,
            retryAfter: 30,
          },
        }
      );

      const message = error.toUserMessage();
      expect(message).toContain('30');
      expect(message).toContain('seconds');
    });

    it('returns user-friendly message for network errors', () => {
      const error = ApiError.fromNetworkError(new Error('Network failed'));
      expect(error.toUserMessage()).toContain('connect');
    });
  });

  describe('toJSON', () => {
    it('returns a plain object representation', () => {
      const error = new ApiError({
        status: 400,
        error: {
          code: 'VALIDATION_ERROR',
          message: 'Invalid input',
          correlationId: 'test-id',
          timestamp: '2024-01-01T00:00:00Z',
          field: 'name',
        },
      });

      const json = error.toJSON();

      expect(json).toEqual({
        name: 'ApiError',
        message: 'Invalid input',
        status: 400,
        code: 'VALIDATION_ERROR',
        correlationId: 'test-id',
        timestamp: '2024-01-01T00:00:00Z',
        field: 'name',
        details: undefined,
        isRetryable: false,
        requiresAuth: false,
      });
    });
  });
});

describe('API_ERROR_CODES', () => {
  it('is composed of the generated backend catalog plus the client-only codes', () => {
    // One catalog. This used to be a hand-maintained list of 17 that claimed to mirror a
    // Python path the generator does not read, and drifted both ways: missing UNAUTHORIZED,
    // METHOD_NOT_ALLOWED, PAYLOAD_TOO_LARGE, UNPROCESSABLE_ENTITY and all ten UPSTREAM_*,
    // while being the only place that knew INVALID_TOKEN, INVALID_API_KEY and
    // CIRCUIT_BREAKER_OPEN — which decide requiresAuth and isRetryable.
    const members = new Set(Object.values(API_ERROR_CODES));
    for (const code of Object.values(ErrorCode)) {
      expect(members, `generated code ${code} is missing`).toContain(code);
    }
    for (const code of Object.values(CLIENT_ERROR_CODES)) {
      expect(members, `client code ${code} is missing`).toContain(code);
    }
    expect(members.size).toBe(
      Object.keys(ErrorCode).length + Object.keys(CLIENT_ERROR_CODES).length
    );
  });

  it('keeps the codes the error class branches on', () => {
    // Each of these drives behaviour, not just wording: requiresAuth, isRetryable, and the
    // onServiceUnavailable callback. Losing one to a catalog change fails silently.
    for (const code of [
      'UNAUTHORIZED',
      'INVALID_TOKEN',
      'INVALID_API_KEY',
      'CIRCUIT_BREAKER_OPEN',
      'SERVICE_UNAVAILABLE',
      'RATE_LIMITED',
    ]) {
      expect(Object.values(API_ERROR_CODES)).toContain(code);
    }
  });

  it('treats a 401 by code as requiring auth even on another status', () => {
    const error = new ApiError({
      status: 500,
      error: {
        code: 'UNAUTHORIZED',
        message: 'no',
        correlationId: 'c',
        timestamp: new Date().toISOString(),
      },
    });
    expect(error.requiresAuth).toBe(true);
  });

  it('client-only codes are exactly the three the browser can mint', () => {
    // A request that never reached a server has no server-assigned code, so these cannot
    // come from the generator. Any growth here is a claim that the backend cannot name
    // something, which deserves to be noticed.
    expect(Object.keys(CLIENT_ERROR_CODES).sort()).toEqual([
      'NETWORK_ERROR',
      'TIMEOUT',
      'UNKNOWN_ERROR',
    ]);
  });

  it('has all expected error codes', () => {
    expect(API_ERROR_CODES.VALIDATION_ERROR).toBe('VALIDATION_ERROR');
    expect(API_ERROR_CODES.INVALID_TOKEN).toBe('INVALID_TOKEN');
    expect(API_ERROR_CODES.FORBIDDEN).toBe('FORBIDDEN');
    expect(API_ERROR_CODES.NOT_FOUND).toBe('NOT_FOUND');
    expect(API_ERROR_CODES.CONFLICT).toBe('CONFLICT');
    expect(API_ERROR_CODES.RATE_LIMITED).toBe('RATE_LIMITED');
    expect(API_ERROR_CODES.INTERNAL_ERROR).toBe('INTERNAL_ERROR');
    expect(API_ERROR_CODES.SERVICE_UNAVAILABLE).toBe('SERVICE_UNAVAILABLE');
    expect(API_ERROR_CODES.NETWORK_ERROR).toBe('NETWORK_ERROR');
    expect(API_ERROR_CODES.TIMEOUT).toBe('TIMEOUT');
  });
});

describe('STATUS_TO_ERROR_CODE', () => {
  it('maps common HTTP status codes to error codes', () => {
    expect(STATUS_TO_ERROR_CODE[400]).toBe('VALIDATION_ERROR');
    // The platform's code for the status. `INVALID_TOKEN` is one *cause* of a 401, and
    // inferring a cause from a status is a guess.
    expect(STATUS_TO_ERROR_CODE[401]).toBe('UNAUTHORIZED');
    expect(STATUS_TO_ERROR_CODE[403]).toBe('FORBIDDEN');
    expect(STATUS_TO_ERROR_CODE[404]).toBe('NOT_FOUND');
    expect(STATUS_TO_ERROR_CODE[405]).toBe('METHOD_NOT_ALLOWED');
    expect(STATUS_TO_ERROR_CODE[409]).toBe('CONFLICT');
    expect(STATUS_TO_ERROR_CODE[413]).toBe('PAYLOAD_TOO_LARGE');
    expect(STATUS_TO_ERROR_CODE[422]).toBe('UNPROCESSABLE_ENTITY');
    expect(STATUS_TO_ERROR_CODE[429]).toBe('RATE_LIMITED');
    expect(STATUS_TO_ERROR_CODE[500]).toBe('INTERNAL_ERROR');
    // Read from the browser's side: a 502 here means the gateway could not reach our own
    // service, so it is unavailability rather than an `UPSTREAM_*` code, which describes
    // our backend failing to reach something else.
    expect(STATUS_TO_ERROR_CODE[502]).toBe('SERVICE_UNAVAILABLE');
    expect(STATUS_TO_ERROR_CODE[503]).toBe('SERVICE_UNAVAILABLE');
    expect(STATUS_TO_ERROR_CODE[504]).toBe('TIMEOUT');
  });

  it('maps every status it claims to a code that exists in the one catalog', () => {
    // A value that is not a real member would produce an ApiError carrying a code nothing
    // can explain — the failure mode the collapse exists to remove.
    const members = new Set<string>(Object.values(API_ERROR_CODES));
    for (const [status, code] of Object.entries(STATUS_TO_ERROR_CODE)) {
      expect(members, `status ${status} maps to unknown code ${code}`).toContain(code);
    }
  });

  it('keeps every status whose wording the error class depends on', () => {
    // `toUserMessage` and `onServiceUnavailable` branch on specific codes. Remapping 502
    // away from SERVICE_UNAVAILABLE silently dropped it from both.
    for (const status of [502, 503]) {
      expect(STATUS_TO_ERROR_CODE[status]).toBe('SERVICE_UNAVAILABLE');
    }
    expect(ApiError.fromStatus(502).toUserMessage()).toMatch(/temporarily unavailable/);
    expect(ApiError.fromStatus(504).toUserMessage()).toMatch(/took too long/);
  });
});
