/**
 * API Client Tests
 *
 * Tests for the unified API client initialization and request handling.
 */

import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import {
  initializeApiClient,
  resetApiClient,
  isApiClientInitialized,
  getApiClient,
  api,
  normalizeHttpErrorBody,
} from '../apiClient';
import { ApiError } from '../errors';
import { shouldRetryQuery } from '@/lib/queryClient';

// Mock ky
vi.mock('ky', () => {
  const createMockResponse = (data: unknown, status = 200) => ({
    json: () => Promise.resolve(data),
    status,
    headers: new Headers(),
  });

  const mockKyInstance = {
    get: vi.fn().mockImplementation(() => createMockResponse({ data: [] })),
    post: vi.fn().mockImplementation(() => createMockResponse({ data: {} })),
    put: vi.fn().mockImplementation(() => createMockResponse({ data: {} })),
    patch: vi.fn().mockImplementation(() => createMockResponse({ data: {} })),
    delete: vi.fn().mockImplementation(() => createMockResponse({})),
    head: vi.fn().mockImplementation(() => Promise.resolve({ headers: new Headers() })),
  };

  const mockKy = Object.assign(
    vi.fn().mockImplementation(() => createMockResponse({})),
    { create: vi.fn().mockReturnValue(mockKyInstance) }
  );

  return {
    default: mockKy,
    HTTPError: class HTTPError extends Error {
      response: Response;
      request?: Request;
      constructor(response: Response) {
        super('HTTP Error');
        this.response = response;
      }
    },
    TimeoutError: class TimeoutError extends Error {
      request?: Request;
      constructor() {
        super('Timeout');
      }
    },
  };
});

// Mock logger
vi.mock('@/utils/logger', () => ({
  logger: {
    debug: vi.fn(),
    info: vi.fn(),
    warn: vi.fn(),
    error: vi.fn(),
  },
}));

describe('API Client', () => {
  const mockConfig = {
    baseUrl: 'https://api.example.com',
    getAccessToken: vi.fn().mockResolvedValue('mock-token'),
    refreshTokens: vi.fn().mockResolvedValue('new-token'),
    onAuthFailure: vi.fn(),
    onError: vi.fn(),
  };

  beforeEach(() => {
    resetApiClient();
    vi.clearAllMocks();
  });

  afterEach(() => {
    resetApiClient();
  });

  describe('initializeApiClient', () => {
    it('should initialize the client with provided config', () => {
      expect(isApiClientInitialized()).toBe(false);

      initializeApiClient(mockConfig);

      expect(isApiClientInitialized()).toBe(true);
    });

    it('should allow reinitialization with warning', () => {
      initializeApiClient(mockConfig);
      initializeApiClient(mockConfig);

      expect(isApiClientInitialized()).toBe(true);
    });
  });

  describe('getApiClient', () => {
    it('should throw if not initialized', () => {
      expect(() => getApiClient()).toThrow('Not initialized');
    });

    it('should return client instance if initialized', () => {
      initializeApiClient(mockConfig);

      const client = getApiClient();
      expect(client).toBeDefined();
    });
  });

  describe('isApiClientInitialized', () => {
    it('should return false before initialization', () => {
      expect(isApiClientInitialized()).toBe(false);
    });

    it('should return true after initialization', () => {
      initializeApiClient(mockConfig);
      expect(isApiClientInitialized()).toBe(true);
    });

    it('should return false after reset', () => {
      initializeApiClient(mockConfig);
      resetApiClient();
      expect(isApiClientInitialized()).toBe(false);
    });
  });

  describe('resetApiClient', () => {
    it('should reset the client state', () => {
      initializeApiClient(mockConfig);
      expect(isApiClientInitialized()).toBe(true);

      resetApiClient();
      expect(isApiClientInitialized()).toBe(false);
    });
  });

  describe('api convenience object', () => {
    beforeEach(() => {
      initializeApiClient(mockConfig);
    });

    it('should have all HTTP methods', () => {
      expect(api.get).toBeDefined();
      expect(api.post).toBeDefined();
      expect(api.put).toBeDefined();
      expect(api.patch).toBeDefined();
      expect(api.delete).toBeDefined();
      expect(api.head).toBeDefined();
      expect(api.raw).toBeDefined();
    });

    it('should return raw client from raw()', () => {
      const client = api.raw();
      expect(client).toBeDefined();
    });
  });
});

describe('ApiError integration', () => {
  it('should be catchable in API calls', async () => {
    const error = new ApiError({
      status: 400,
      error: {
        code: 'VALIDATION_ERROR',
        message: 'Invalid input',
        correlationId: 'test-123',
        timestamp: '2024-01-01T00:00:00Z',
      },
    });

    try {
      throw error;
    } catch (e) {
      expect(ApiError.isApiError(e)).toBe(true);
      if (ApiError.isApiError(e)) {
        expect(e.code).toBe('VALIDATION_ERROR');
        expect(e.status).toBe(400);
      }
    }
  });
});

describe('normalizeHttpErrorBody (N-2 regression: 403/404 retry storm)', () => {
  it('keeps the reason from a Powertools {statusCode, message} body', () => {
    // What `raise BadRequestError(...)` and request-model validation return.
    const body = {
      statusCode: 400,
      message: 'configuration.settings.identity: Extra inputs are not permitted',
    } as never;
    const apiError = new ApiError(normalizeHttpErrorBody(body, 400, 'abc'));
    expect(apiError.message).toBe(
      'configuration.settings.identity: Extra inputs are not permitted'
    );
    expect(apiError.status).toBe(400);
  });

  it('still defaults when the body carries no reason at all', () => {
    const apiError = new ApiError(normalizeHttpErrorBody({} as never, 502, 'abc'));
    expect(apiError.message).toBe('HTTP 502 error');
  });

  it('prefers the standard envelope when both are present', () => {
    const body = { message: 'outer', error: { code: 'X', message: 'inner' } } as never;
    expect(new ApiError(normalizeHttpErrorBody(body, 400, 'abc')).message).toBe('inner');
  });

  it('stamps the HTTP status even when the backend envelope omits a top-level status', () => {
    // The real backend error envelope: { error: {...}, meta: {...} } — NO top-level status.
    const body = {
      error: { code: 'FORBIDDEN', message: 'Access denied' },
      meta: { correlationId: 'abc' },
    } as never;

    const normalized = normalizeHttpErrorBody(body, 403, 'abc');
    const apiError = new ApiError(normalized);

    expect(apiError.status).toBe(403);
    expect(apiError.code).toBe('FORBIDDEN');
    // The whole point: a status-carrying 403 is NOT retried by the query client.
    expect(shouldRetryQuery(0, apiError)).toBe(false);
  });

  it('synthesizes code/message from status when the body has no error object (authorizer 403)', () => {
    // API Gateway / custom-authorizer Deny returns e.g. { Message: "..." } — no `error`.
    const body = { Message: 'User is not authorized' } as never;

    const normalized = normalizeHttpErrorBody(body, 403, 'unknown');
    const apiError = new ApiError(normalized);

    expect(apiError.status).toBe(403);
    expect(apiError.code).toBe('FORBIDDEN');
    expect(shouldRetryQuery(0, apiError)).toBe(false);
  });

  it('preserves backend-provided code/message/field over status-derived defaults', () => {
    const body = {
      error: { code: 'VALIDATION_ERROR', message: 'Bad name', field: 'name' },
    } as never;

    const apiError = new ApiError(normalizeHttpErrorBody(body, 400, 'cid'));

    expect(apiError.status).toBe(400);
    expect(apiError.code).toBe('VALIDATION_ERROR');
    expect(apiError.message).toBe('Bad name');
    expect(apiError.field).toBe('name');
  });

  it('documents the OLD bug: an undefined status defeats 4xx retry suppression', () => {
    // Without normalization, ApiError.status was undefined → shouldRetryQuery
    // fell through and RETRIED the 403 (the storm). This locks in why we normalize.
    const buggy = new ApiError({
      status: undefined as never,
      error: {
        code: 'FORBIDDEN',
        message: 'Access denied',
        correlationId: 'x',
        timestamp: 'x',
      },
    });
    expect(buggy.status).toBeUndefined();
    expect(shouldRetryQuery(0, buggy)).toBe(true); // would storm — hence the fix
  });
});

describe('ky retry.shouldRetry (HTTP-layer 4xx retry storm regression)', () => {
  /**
   * Our beforeError hook replaces ky's HTTPError with ApiError, so ky's
   * built-in `statusCodes` gate (`error instanceof HTTPError`) never matches
   * and ky fell through to retrying EVERY failed GET — 3 extra requests per
   * 403/404 (observed as the provenance-404 storm on asset detail). The
   * `shouldRetry` option takes precedence over the built-in checks, so it
   * must re-apply the transient-only policy against ApiError.status.
   */
  type ShouldRetry = (state: { error: Error; retryCount: number }) => boolean | undefined;

  async function getConfiguredShouldRetry(): Promise<ShouldRetry> {
    const ky = (await import('ky')).default as unknown as {
      create: ReturnType<typeof vi.fn>;
    };
    initializeApiClient({
      baseUrl: 'https://api.example.com',
      getAccessToken: vi.fn().mockResolvedValue('token'),
      refreshTokens: vi.fn().mockResolvedValue('token'),
      onAuthFailure: vi.fn(),
    });
    const calls = ky.create.mock.calls;
    const createOptions = calls[calls.length - 1]?.[0] as {
      retry: { shouldRetry: ShouldRetry };
    };
    return createOptions.retry.shouldRetry;
  }

  const apiErrorWithStatus = (status: number) =>
    new ApiError(
      normalizeHttpErrorBody({ error: { code: 'X', message: 'x' } } as never, status, 'cid')
    );

  it('never retries non-transient 4xx ApiErrors (403/404/401/409)', async () => {
    const shouldRetry = await getConfiguredShouldRetry();
    for (const status of [400, 401, 403, 404, 409, 422, 429]) {
      expect(shouldRetry({ error: apiErrorWithStatus(status), retryCount: 1 })).toBe(false);
    }
  });

  it('retries transient statuses (408/5xx)', async () => {
    const shouldRetry = await getConfiguredShouldRetry();
    for (const status of [408, 500, 502, 503, 504]) {
      expect(shouldRetry({ error: apiErrorWithStatus(status), retryCount: 1 })).toBe(true);
    }
  });

  it('defers to ky defaults for non-ApiError failures (network errors)', async () => {
    const shouldRetry = await getConfiguredShouldRetry();
    expect(shouldRetry({ error: new TypeError('fetch failed'), retryCount: 1 })).toBeUndefined();
  });
});
