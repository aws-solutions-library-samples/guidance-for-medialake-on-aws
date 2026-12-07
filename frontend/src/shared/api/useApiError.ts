/**
 * API Error Handling Hook
 *
 * Provides centralized error handling for API operations with:
 * - Toast notifications
 * - Logging via centralized logger
 * - i18n-aware error messages
 * - Custom error handlers
 *
 * @example
 * ```tsx
 * function MyComponent() {
 *   const { handleError } = useApiError();
 *   const createAsset = useCreateAsset({
 *     onError: handleError,
 *   });
 *
 *   // Or handle manually
 *   const handleSubmit = async () => {
 *     try {
 *       await createAsset.mutateAsync(data);
 *     } catch (error) {
 *       handleError(error);
 *     }
 *   };
 * }
 * ```
 */

import { useCallback } from 'react';
import { useI18n } from '@/i18n';
import type { TranslateFn } from '@/i18n';
import { logger } from '@/utils/logger';
import { ApiError, API_ERROR_CODES, type ApiErrorCode } from './errors';

// Types

export interface UseApiErrorOptions {
  /** Show toast notification on error (default: true) */
  showToast?: boolean;

  /** Log error via centralized logger (default: true) */
  logError?: boolean;

  /** Custom handler called for all errors */
  onError?: (error: ApiError) => void;

  /** Custom handler for specific error codes */
  onErrorCode?: Partial<Record<ApiErrorCode, (error: ApiError) => void>>;

  /** Suppress toast for specific error codes */
  suppressToastFor?: ApiErrorCode[];

  /** Component name for logging context */
  componentName?: string;
}

export interface UseApiErrorReturn {
  /** Handle any error, converting to ApiError if needed */
  handleError: (error: unknown) => void;

  /** Handle an ApiError specifically */
  handleApiError: (error: ApiError) => void;

  /** Get user-friendly message for an error */
  getErrorMessage: (error: unknown) => string;

  /** Check if error is a specific type */
  isErrorCode: (error: unknown, code: ApiErrorCode) => boolean;

  /** Check if error requires authentication */
  requiresAuth: (error: unknown) => boolean;

  /** Check if error is retryable */
  isRetryable: (error: unknown) => boolean;
}

// Toast Integration

// Toast integration — routes API errors through the shared, standardized toast
// system (policy + theming + telemetry live there). The (message, description)
// call shape maps to the shared API's `(message, { description })`.
import { toast as sharedToast } from '@/shared/toast';

interface ToastFn {
  error: (message: string, description?: string) => void;
  warning: (message: string, description?: string) => void;
  info: (message: string, description?: string) => void;
}

const toast: ToastFn = {
  error: (message: string, description?: string) => sharedToast.error(message, { description }),
  warning: (message: string, description?: string) => sharedToast.warning(message, { description }),
  info: (message: string, description?: string) => sharedToast.info(message, { description }),
};

// Hook Implementation

/**
 * Hook for centralized API error handling.
 */
export function useApiError(options: UseApiErrorOptions = {}): UseApiErrorReturn {
  const {
    showToast = true,
    logError = true,
    onError,
    onErrorCode,
    suppressToastFor = [],
    componentName,
  } = options;

  // Cast t to simpler type to avoid deep type instantiation issues with i18n generics
  const { t: translate } = useI18n('common');
  const t: TranslateFn = translate;

  /**
   * Get i18n-aware error message for an ApiError
   */

  const getErrorMessage = useCallback(
    (error: unknown): string => {
      if (!ApiError.isApiError(error)) {
        if (error instanceof Error) {
          return error.message;
        }
        return t('ERRORS.UNKNOWN');
      }

      // Map error codes to i18n keys
      const messageKey = getErrorMessageKey(error.code);
      const translatedMessage = t(messageKey, { defaultValue: '' }) || '';

      // Return translated message or fallback to error's user message
      return translatedMessage || error.toUserMessage();
    },
    [translate] // eslint-disable-line react-hooks/exhaustive-deps -- Using translate alias
  );

  /**
   * Handle an ApiError
   */

  const handleApiError = useCallback(
    (error: ApiError) => {
      const logContext = {
        code: error.code,
        status: error.status,
        message: error.message,
        correlationId: error.correlationId,
        field: error.field,
        ...(componentName && { component: componentName }),
      };

      // Log the error
      if (logError) {
        logger.error('[ApiError]', logContext);
      }

      // Call custom error handler
      onError?.(error);

      // Call error-code-specific handler
      const codeHandler = onErrorCode?.[error.code];
      if (codeHandler) {
        codeHandler(error);
      }

      // Show toast notification
      if (showToast && !suppressToastFor.includes(error.code)) {
        const message = getErrorMessage(error);

        if (error.status >= 500) {
          toast.error(t('ERRORS.SERVER_ERROR_TITLE'), message);
        } else if (error.code === API_ERROR_CODES.VALIDATION_ERROR) {
          toast.warning(t('ERRORS.VALIDATION_TITLE'), message);
        } else if (error.requiresAuth) {
          toast.info(t('ERRORS.SESSION_EXPIRED_TITLE'), message);
        } else {
          toast.error(t('ERRORS.ERROR_TITLE'), message);
        }
      }
    },
    // eslint-disable-next-line react-hooks/exhaustive-deps -- Using translate alias
    [
      logError,
      showToast,
      suppressToastFor,
      onError,
      onErrorCode,
      componentName,
      getErrorMessage,
      translate,
    ]
  );

  /**
   * Handle any error, converting to ApiError if needed
   */
  const handleError = useCallback(
    (error: unknown) => {
      if (ApiError.isApiError(error)) {
        handleApiError(error);
        return;
      }

      // Convert unknown errors to ApiError
      if (error instanceof Error) {
        const apiError = ApiError.fromNetworkError(error);
        handleApiError(apiError);
        return;
      }

      // Handle completely unknown errors
      const apiError = new ApiError({
        status: 0,
        error: {
          code: API_ERROR_CODES.UNKNOWN_ERROR,
          message: String(error),
          correlationId: 'client-' + crypto.randomUUID(),
          timestamp: new Date().toISOString(),
        },
      });
      handleApiError(apiError);
    },
    [handleApiError]
  );

  /**
   * Check if error has a specific code
   */
  const isErrorCode = useCallback((error: unknown, code: ApiErrorCode): boolean => {
    return ApiError.isApiError(error) && error.code === code;
  }, []);

  /**
   * Check if error requires authentication
   */
  const requiresAuth = useCallback((error: unknown): boolean => {
    return ApiError.isApiError(error) && error.requiresAuth;
  }, []);

  /**
   * Check if error is retryable
   */
  const isRetryable = useCallback((error: unknown): boolean => {
    return ApiError.isApiError(error) && error.isRetryable;
  }, []);

  return {
    handleError,
    handleApiError,
    getErrorMessage,
    isErrorCode,
    requiresAuth,
    isRetryable,
  };
}

// Helper Functions

/**
 * Map error codes to i18n message keys.
 *
 * `Partial`, deliberately. The catalog is now the whole backend vocabulary — fifty codes,
 * most of them another domain's (`REVIEW_CLOSED`, `MAX_WIDGETS_EXCEEDED`) and meaningless
 * as a generic toast. An exhaustive `Record` would demand a translation for every one and
 * get fifty ways of writing "something went wrong"; the runtime already falls through to
 * `COMMON.ERRORS.UNKNOWN`, so exhaustiveness was a compile-time demand with no runtime
 * need. Codes worth their own wording are listed; the rest fall back on purpose.
 */
function getErrorMessageKey(code: ApiErrorCode): string {
  const keyMap: Partial<Record<ApiErrorCode, string>> = {
    [API_ERROR_CODES.VALIDATION_ERROR]: 'COMMON.ERRORS.VALIDATION',
    [API_ERROR_CODES.INVALID_PAGINATION_TOKEN]: 'COMMON.ERRORS.INVALID_PAGINATION',
    [API_ERROR_CODES.UNAUTHORIZED]: 'COMMON.ERRORS.SESSION_EXPIRED',
    [API_ERROR_CODES.INVALID_TOKEN]: 'COMMON.ERRORS.SESSION_EXPIRED',
    [API_ERROR_CODES.INVALID_API_KEY]: 'COMMON.ERRORS.INVALID_API_KEY',
    [API_ERROR_CODES.FORBIDDEN]: 'COMMON.ERRORS.FORBIDDEN',
    [API_ERROR_CODES.TENANT_MISMATCH]: 'COMMON.ERRORS.TENANT_MISMATCH',
    [API_ERROR_CODES.SYSTEM_RESOURCE]: 'COMMON.ERRORS.SYSTEM_RESOURCE',
    [API_ERROR_CODES.NOT_FOUND]: 'COMMON.ERRORS.NOT_FOUND',
    [API_ERROR_CODES.CONFLICT]: 'COMMON.ERRORS.CONFLICT',
    [API_ERROR_CODES.RATE_LIMITED]: 'COMMON.ERRORS.RATE_LIMITED',
    [API_ERROR_CODES.INTERNAL_ERROR]: 'COMMON.ERRORS.SERVER_ERROR',
    [API_ERROR_CODES.CIRCUIT_BREAKER_OPEN]: 'COMMON.ERRORS.SERVICE_UNAVAILABLE',
    [API_ERROR_CODES.ROLLBACK_FAILED]: 'COMMON.ERRORS.SERVER_ERROR',
    [API_ERROR_CODES.SERVICE_UNAVAILABLE]: 'COMMON.ERRORS.SERVICE_UNAVAILABLE',
    [API_ERROR_CODES.UPSTREAM_TIMEOUT]: 'COMMON.ERRORS.TIMEOUT',
    [API_ERROR_CODES.NETWORK_ERROR]: 'COMMON.ERRORS.NETWORK_ERROR',
    [API_ERROR_CODES.TIMEOUT]: 'COMMON.ERRORS.TIMEOUT',
    [API_ERROR_CODES.UNKNOWN_ERROR]: 'COMMON.ERRORS.UNKNOWN',
  };

  return keyMap[code] || 'COMMON.ERRORS.UNKNOWN';
}

// Utility: Global Error Handler Setup

/**
 * Create a global error handler for the API client.
 * Call this once at app initialization.
 *
 * @example
 * ```ts
 * // In your app setup
 * initializeApiClient({
 *   // ... other config
 *   onError: createGlobalErrorHandler({
 *     onAuthRequired: () => router.navigate('/login'),
 *   }),
 * });
 * ```
 */
export interface GlobalErrorHandlerOptions {
  /** Callback when auth is required (401/invalid token) */
  onAuthRequired?: () => void;

  /** Callback when rate limited (429) */
  onRateLimited?: (retryAfter: number) => void;

  /** Callback when service unavailable (503) */
  onServiceUnavailable?: () => void;

  /** Log errors (default: true) */
  logErrors?: boolean;
}

export function createGlobalErrorHandler(
  options: GlobalErrorHandlerOptions = {}
): (error: ApiError) => void {
  const { onAuthRequired, onRateLimited, onServiceUnavailable, logErrors = true } = options;

  return (error: ApiError) => {
    // Log all errors
    if (logErrors) {
      logger.error('[GlobalApiError]', {
        code: error.code,
        status: error.status,
        message: error.message,
        correlationId: error.correlationId,
      });
    }

    // Handle specific error types
    if (error.requiresAuth && onAuthRequired) {
      onAuthRequired();
    }

    if (error.code === API_ERROR_CODES.RATE_LIMITED && onRateLimited && error.rateLimit) {
      onRateLimited(error.rateLimit.retryAfter);
    }

    if (
      (error.code === API_ERROR_CODES.SERVICE_UNAVAILABLE ||
        error.code === API_ERROR_CODES.CIRCUIT_BREAKER_OPEN) &&
      onServiceUnavailable
    ) {
      onServiceUnavailable();
    }
  };
}
