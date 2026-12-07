/**
 * API Client Initialization
 *
 * Initializes the unified API client with authentication integration.
 * Call this once after the auth provider is created.
 */

import { initializeApiClient, createGlobalErrorHandler } from '@/shared/api';
import type { QueryClient } from '@tanstack/react-query';
import type { IAuthProvider } from '@/features/auth';
import {
  captureAuthenticatedSessionOwner,
  handleAuthenticatedSessionFailure,
  isAuthSessionOwnerCurrent,
  type AuthSessionOwner,
} from '@/features/auth/sessionFailure';
import { logger } from '@/utils/logger';

/**
 * Configuration for API client initialization
 */
export interface InitApiClientOptions {
  /** Auth provider instance for token management */
  authProvider: IAuthProvider;
  /** API base URL (defaults to VITE_API_BASE_URL) */
  baseUrl?: string;
  /** Existing application QueryClient used for session cleanup */
  queryClient?: QueryClient;
  /** Callback when authentication fails (e.g., navigate to login) */
  onAuthFailure?: () => void;
  /** Request timeout in milliseconds (default: 30000) */
  timeout?: number;
}

/**
 * Default auth failure handler - logs and could trigger navigation
 */
function defaultAuthFailureHandler(): void {
  logger.warn('[ApiClient] Authentication failed, session may have expired');
  // In a real implementation, this would trigger navigation to login
  // For now, we let the auth provider handle this via its sign-out flow
}

/**
 * Initialize the API client with the auth provider.
 *
 * This function:
 * 1. Connects token management to the auth provider
 * 2. Sets up automatic 401 handling with token refresh
 * 3. Configures global error handling
 *
 * The default base URL is `/v1` for same-origin requests through CloudFront,
 * which routes to API Gateway. This can be overridden via VITE_API_BASE_URL.
 *
 * @param options - Configuration options
 *
 * @example
 * ```ts
 * // In main.tsx after creating auth provider
 * const authProvider = new CognitoAuthProvider(config);
 * initApiClientWithAuth({ authProvider });
 * ```
 */
export function initApiClientWithAuth(options: InitApiClientOptions): void {
  const {
    authProvider,
    // Default to /v1 for CloudFront API routing
    baseUrl = import.meta.env.VITE_API_BASE_URL || '/v1',
    queryClient,
    onAuthFailure = defaultAuthFailureHandler,
    timeout = 30000,
  } = options;

  initializeApiClient({
    baseUrl,
    timeout,

    /**
     * Get access token from auth provider
     */
    getAccessToken: async () => {
      try {
        const token = await authProvider.getAccessToken(false);
        return token;
      } catch (error) {
        logger.debug('[ApiClient] No access token available', {
          error: error instanceof Error ? error.message : String(error),
        });
        return null;
      }
    },

    /**
     * Refresh tokens via auth provider
     */
    refreshTokens: async () => {
      logger.debug('[ApiClient] Refreshing tokens');
      const result = await authProvider.refreshTokens();
      return result.tokens.accessToken;
    },

    /** Capture the exact authenticated session that owns this refresh. */
    captureAuthRefreshOwner: () => captureAuthenticatedSessionOwner(authProvider),

    /** Ignore completion from a replaced provider/session. */
    isAuthRefreshOwnerCurrent: (owner) =>
      (owner as AuthSessionOwner | null)?.authProvider === authProvider &&
      isAuthSessionOwnerCurrent(owner as AuthSessionOwner | null),

    /**
     * Handle auth failure (refresh failed)
     */
    onAuthFailure: (owner) => {
      const sessionOwner = owner as AuthSessionOwner | null;
      if (!sessionOwner || sessionOwner.authProvider !== authProvider) return;
      logger.warn('[ApiClient] Token refresh failed, resetting authenticated session');
      void handleAuthenticatedSessionFailure({
        owner: sessionOwner,
        queryClient,
        onAuthFailure,
      });
    },

    /**
     * Global error handler for all API errors
     */
    onError: createGlobalErrorHandler({
      logErrors: true,
      onAuthRequired: () => {
        logger.info('[ApiClient] Auth required, will attempt refresh');
      },
      onRateLimited: (retryAfter) => {
        logger.warn('[ApiClient] Rate limited', { retryAfter });
      },
      onServiceUnavailable: () => {
        logger.error('[ApiClient] Service unavailable');
      },
    }),
  });

  logger.info('[ApiClient] Initialized with auth provider', { baseUrl });
}
