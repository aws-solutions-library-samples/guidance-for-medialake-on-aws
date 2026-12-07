/**
 * API Error Types and Constants
 *
 * Typed error handling over the **one** backend error-code catalog:
 * `ErrorCode` in `./errorCodes`, generated from the Python exception classes and the
 * `ErrorCodes` constant catalog by `scripts/generate-error-codes.py`.
 */

import { ErrorCode } from './errorCodes';

// Error Codes

/**
 * Codes the **browser** mints, which no backend catalog can contain.
 *
 * A request that never reached a server has no server-assigned code, so these three
 * cannot come from the generator and are declared here — the only hand-written codes
 * left, and the reason this file composes a catalog rather than being one.
 */
export const CLIENT_ERROR_CODES = {
  /** No response at all — DNS failure, offline, connection refused. */
  NETWORK_ERROR: 'NETWORK_ERROR',
  /** The client gave up waiting. Distinct from an upstream 504, which the server saw. */
  TIMEOUT: 'TIMEOUT',
  /** Nothing usable could be read out of the failure. */
  UNKNOWN_ERROR: 'UNKNOWN_ERROR',
} as const;

/**
 * Every error code this client can hold — the generated backend catalog plus the three
 * client-side ones.
 *
 * Previously a hand-maintained list of 17 that claimed to mirror a Python path which did
 * not match the generator's inputs, and drifted from it in both directions: it was missing
 * `UNAUTHORIZED`, `METHOD_NOT_ALLOWED`, `PAYLOAD_TOO_LARGE`, `UNPROCESSABLE_ENTITY` and all
 * ten `UPSTREAM_*` codes, while being the only place that knew about `INVALID_TOKEN`,
 * `INVALID_API_KEY` and `CIRCUIT_BREAKER_OPEN`. Those last three are load-bearing here —
 * they decide `requiresAuth` and `isRetryable` — and the generator missed them because it
 * read only exception classes and they are declared as catalog constants. Teaching the
 * generator to read both is what made one catalog possible.
 */
export const API_ERROR_CODES = {
  ...ErrorCode,
  ...CLIENT_ERROR_CODES,
} as const;

export type ApiErrorCode = (typeof API_ERROR_CODES)[keyof typeof API_ERROR_CODES];

/**
 * HTTP status code to error code mapping.
 *
 * Used when a response carries no error envelope of its own, so a code has to be inferred
 * from the status alone. These are read from the **browser's** point of view, which is why
 * 502 and 504 map to `SERVICE_UNAVAILABLE` and `TIMEOUT` rather than to the `UPSTREAM_*`
 * family: those codes describe our backend failing to reach something *else*, and a 502
 * arriving here means the gateway could not reach our own service. Mapping them to
 * `UPSTREAM_*` also silently dropped a 502 out of `toUserMessage`'s "temporarily
 * unavailable" wording and out of the `onServiceUnavailable` callback.
 *
 * 401 maps to `UNAUTHORIZED` — the platform's code for that status. `INVALID_TOKEN` is one
 * *cause* of a 401, and inferring a cause from a status is a guess.
 */
export const STATUS_TO_ERROR_CODE: Record<number, ApiErrorCode> = {
  400: API_ERROR_CODES.VALIDATION_ERROR,
  401: API_ERROR_CODES.UNAUTHORIZED,
  403: API_ERROR_CODES.FORBIDDEN,
  404: API_ERROR_CODES.NOT_FOUND,
  405: API_ERROR_CODES.METHOD_NOT_ALLOWED,
  409: API_ERROR_CODES.CONFLICT,
  413: API_ERROR_CODES.PAYLOAD_TOO_LARGE,
  422: API_ERROR_CODES.UNPROCESSABLE_ENTITY,
  429: API_ERROR_CODES.RATE_LIMITED,
  500: API_ERROR_CODES.INTERNAL_ERROR,
  502: API_ERROR_CODES.SERVICE_UNAVAILABLE,
  503: API_ERROR_CODES.SERVICE_UNAVAILABLE,
  504: API_ERROR_CODES.TIMEOUT,
};

// API Error Response Types

/**
 * Standard API error response structure from backend.
 * Matches format from infrastructure/lambdas/shared/errors.py ErrorResponse
 */
export interface ApiErrorResponseBody {
  status: number;
  error: {
    code: string;
    message: string;
    correlationId: string;
    timestamp: string;
    field?: string;
    details?: Record<string, unknown>;
    /**
     * Field-level validation failures (422 `ASSET_VALIDATION_FAILED` and
     * kindred reject shapes). Each entry is `{ field, rule, message }` where
     * `field` may be a dotted `namespace.field` path.
     */
    validationErrors?: FieldValidationError[];
  };
}

/** One field-level validation failure from a 422 reject body. */
export interface FieldValidationError {
  /** Field path — may be `namespace.field` or a bare field name. */
  field?: string;
  /** Machine-readable rule id (e.g. `editable`, `required`, `type`). */
  rule?: string;
  /** Human-readable message. */
  message?: string;
}

/**
 * Rate limit information from response headers
 */
export interface RateLimitInfo {
  /** Maximum requests allowed in the window */
  limit: number;
  /** Remaining requests in current window */
  remaining: number;
  /** Unix timestamp when the limit resets */
  resetTime: number;
  /** Seconds until client can retry */
  retryAfter: number;
}

// ApiError Class

/**
 * Typed API error for consistent error handling across the application.
 *
 * Provides:
 * - Typed error codes matching backend
 * - Correlation ID for debugging
 * - Field-level error info for form validation
 * - Retry information for rate limits
 * - Type guard for instanceof checks
 *
 * @example
 * ```ts
 * try {
 *   await api.post('/assets', data);
 * } catch (error) {
 *   if (ApiError.isApiError(error)) {
 *     if (error.code === API_ERROR_CODES.VALIDATION_ERROR) {
 *       // Handle validation error
 *       logger.info('Field:', error.field);
 *     }
 *     logger.info('Correlation ID:', error.correlationId);
 *   }
 * }
 * ```
 */
export class ApiError extends Error {
  /** HTTP status code */
  readonly status: number;

  /** Machine-readable error code */
  readonly code: ApiErrorCode;

  /** Correlation ID for tracing requests across services */
  readonly correlationId: string;

  /** ISO timestamp of when the error occurred */
  readonly timestamp: string;

  /** Field name for validation errors */
  readonly field?: string;

  /** Additional error details */
  readonly details?: Record<string, unknown>;

  /** Field-level validation failures (422 reject bodies). */
  readonly validationErrors?: FieldValidationError[];

  /** Rate limit info (populated for 429 responses) */
  readonly rateLimit?: RateLimitInfo;

  /** Whether the error is retryable (5xx or rate limit) */
  readonly isRetryable: boolean;

  /** Whether the error requires authentication refresh */
  readonly requiresAuth: boolean;

  constructor(
    response: ApiErrorResponseBody,
    options?: {
      rateLimit?: RateLimitInfo;
    }
  ) {
    super(response.error.message);
    this.name = 'ApiError';
    this.status = response.status;
    this.code = (response.error.code as ApiErrorCode) || API_ERROR_CODES.UNKNOWN_ERROR;
    this.correlationId = response.error.correlationId || 'unknown';
    this.timestamp = response.error.timestamp || new Date().toISOString();
    this.field = response.error.field;
    this.details = response.error.details;
    this.validationErrors = response.error.validationErrors;
    this.rateLimit = options?.rateLimit;

    // Determine if retryable
    this.isRetryable =
      this.status >= 500 ||
      this.status === 429 ||
      this.code === API_ERROR_CODES.CIRCUIT_BREAKER_OPEN;

    // Determine if auth is required
    this.requiresAuth =
      this.status === 401 ||
      this.code === API_ERROR_CODES.UNAUTHORIZED ||
      this.code === API_ERROR_CODES.INVALID_TOKEN ||
      this.code === API_ERROR_CODES.INVALID_API_KEY;

    // Maintain proper stack trace in V8 environments
    if (Error.captureStackTrace) {
      Error.captureStackTrace(this, ApiError);
    }
  }

  /**
   * Type guard to check if an error is an ApiError
   */
  static isApiError(error: unknown): error is ApiError {
    return error instanceof ApiError;
  }

  /**
   * Create an ApiError from a network error (no response)
   */
  static fromNetworkError(originalError: Error): ApiError {
    return new ApiError({
      status: 0,
      error: {
        code: API_ERROR_CODES.NETWORK_ERROR,
        message: originalError.message || 'Network request failed',
        correlationId: 'client-' + crypto.randomUUID(),
        timestamp: new Date().toISOString(),
      },
    });
  }

  /**
   * Create an ApiError from a timeout
   */
  static fromTimeout(url: string): ApiError {
    return new ApiError({
      status: 408,
      error: {
        code: API_ERROR_CODES.TIMEOUT,
        message: `Request to ${url} timed out`,
        correlationId: 'client-' + crypto.randomUUID(),
        timestamp: new Date().toISOString(),
      },
    });
  }

  /**
   * Create an ApiError from an HTTP response status
   */
  static fromStatus(status: number, message?: string): ApiError {
    const code = STATUS_TO_ERROR_CODE[status] || API_ERROR_CODES.UNKNOWN_ERROR;
    return new ApiError({
      status,
      error: {
        code,
        message: message || `HTTP ${status} error`,
        correlationId: 'client-' + crypto.randomUUID(),
        timestamp: new Date().toISOString(),
      },
    });
  }

  /**
   * Normalize any unknown error into an ApiError.
   *
   * If the error is already an ApiError, returns it as-is.
   * Otherwise wraps it in an ApiError with UNKNOWN_ERROR code.
   * This ensures consistent error typing in mutation callbacks.
   */
  static fromUnknown(error: unknown): ApiError {
    if (error instanceof ApiError) return error;

    const message =
      error instanceof Error ? error.message : typeof error === 'string' ? error : 'Unknown error';

    return new ApiError({
      status: 0,
      error: {
        code: API_ERROR_CODES.UNKNOWN_ERROR,
        message,
        correlationId: 'client-' + crypto.randomUUID(),
        timestamp: new Date().toISOString(),
      },
    });
  }

  /**
   * Get a user-friendly error message for display
   */
  toUserMessage(): string {
    switch (this.code) {
      case API_ERROR_CODES.VALIDATION_ERROR:
        return this.field
          ? `Invalid value for ${this.field}: ${this.message}`
          : `Validation error: ${this.message}`;
      case API_ERROR_CODES.NOT_FOUND:
        return 'The requested resource was not found';
      case API_ERROR_CODES.FORBIDDEN:
        return 'You do not have permission to perform this action';
      case API_ERROR_CODES.TENANT_MISMATCH:
        return 'Access denied: resource belongs to a different organization';
      case API_ERROR_CODES.RATE_LIMITED:
        return this.rateLimit
          ? `Too many requests. Please try again in ${this.rateLimit.retryAfter} seconds`
          : 'Too many requests. Please try again later';
      case API_ERROR_CODES.CONFLICT:
        return 'This resource already exists or conflicts with another';
      case API_ERROR_CODES.UNAUTHORIZED:
      case API_ERROR_CODES.INVALID_TOKEN:
      case API_ERROR_CODES.INVALID_API_KEY:
        return 'Your session has expired. Please sign in again';
      case API_ERROR_CODES.SERVICE_UNAVAILABLE:
      case API_ERROR_CODES.CIRCUIT_BREAKER_OPEN:
        return 'Service is temporarily unavailable. Please try again later';
      case API_ERROR_CODES.UPSTREAM_TIMEOUT:
      case API_ERROR_CODES.TIMEOUT:
        return 'The request took too long. Please try again';
      case API_ERROR_CODES.NETWORK_ERROR:
        return 'Unable to connect to the server. Please check your internet connection';
      default:
        return this.message || 'An unexpected error occurred';
    }
  }

  /**
   * Convert to a plain object for logging
   */
  toJSON(): Record<string, unknown> {
    return {
      name: this.name,
      message: this.message,
      status: this.status,
      code: this.code,
      correlationId: this.correlationId,
      timestamp: this.timestamp,
      field: this.field,
      details: this.details,
      validationErrors: this.validationErrors,
      isRetryable: this.isRetryable,
      requiresAuth: this.requiresAuth,
    };
  }
}
