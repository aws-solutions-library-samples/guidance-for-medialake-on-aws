/**
 * Authenticated Ky HTTP Client
 *
 * Provides a configured Ky instance with automatic token injection
 * and 401 handling with token refresh coordination.
 */

import ky, {
  type KyInstance,
  type Options,
  type BeforeRequestHook,
  type AfterResponseHook,
} from 'ky';
import type { TokenManager } from '../token-manager/TokenManager';

/**
 * Configuration for creating an authenticated Ky instance
 */
export interface AuthKyConfig {
  /** Base URL for API requests */
  baseUrl?: string;
  /** Function to get the current access token */
  getAccessToken: () => Promise<string | null>;
  /** Function to refresh tokens */
  refreshTokens: () => Promise<string>;
  /** Function to call when refresh fails (triggers sign-out) */
  onRefreshFailure: () => void;
  /** TokenManager for refresh coordination */
  tokenManager: TokenManager;
  /** Additional Ky options */
  kyOptions?: Options;
}

/**
 * Creates a beforeRequest hook that injects the Bearer token
 *
 * Ky Injects Token
 *
 * @param getAccessToken - Function to get the current access token
 * @returns BeforeRequestHook that adds Authorization header
 */
export function createTokenInjectionHook(
  getAccessToken: () => Promise<string | null>
): BeforeRequestHook {
  return async (request) => {
    const token = await getAccessToken();
    if (token) {
      request.headers.set('Authorization', `Bearer ${token}`);
    }
  };
}

/**
 * Creates an afterResponse hook that handles 401 responses
 *
 * 401 Triggers Refresh and Retry
 * Refresh Failure Triggers Sign-out
 *
 * @param config - Configuration with refresh and sign-out functions
 * @returns AfterResponseHook that handles 401 responses
 */
export function createUnauthorizedHandler(config: {
  refreshTokens: () => Promise<string>;
  onRefreshFailure: () => void;
  tokenManager: TokenManager;
}): AfterResponseHook {
  const { refreshTokens, onRefreshFailure, tokenManager } = config;

  return async (request, _options, response, state) => {
    // Only handle 401 responses on the first attempt to avoid infinite loops
    if (response.status !== 401 || state.retryCount > 0) {
      return response;
    }

    try {
      // Coordinate refresh through TokenManager to prevent concurrent refreshes
      // This satisfies Concurrent Refresh Coordination
      const newToken = await tokenManager.coordinateRefresh(async () => {
        const token = await refreshTokens();
        // Return a minimal AuthTokens object for coordination
        // The actual token storage is handled by the refreshTokens function
        return {
          accessToken: token,
          expiresIn: 3600, // Default, actual value set by refreshTokens
          tokenType: 'Bearer' as const,
          issuedAt: Math.floor(Date.now() / 1000),
        };
      });

      // Create a new request with the refreshed token
      const headers = new Headers(request.headers);
      headers.set('Authorization', `Bearer ${newToken.accessToken}`);

      // Use ky.retry() to retry the request with the new token
      return ky.retry({
        request: new Request(request, { headers }),
        code: 'TOKEN_REFRESHED',
      });
    } catch {
      // Refresh failed - trigger sign-out
      // This satisfies Refresh Failure Triggers Sign-out
      onRefreshFailure();

      // Return the original 401 response
      return response;
    }
  };
}

/**
 * Creates an authenticated Ky instance with automatic token injection
 * and 401 handling with refresh coordination.
 *
 * @param config - Configuration for the authenticated Ky instance
 * @returns Configured Ky instance
 */
export function createAuthKy(config: AuthKyConfig): KyInstance {
  const {
    baseUrl,
    getAccessToken,
    refreshTokens,
    onRefreshFailure,
    tokenManager,
    kyOptions = {},
  } = config;

  const beforeRequestHook = createTokenInjectionHook(getAccessToken);
  const afterResponseHook = createUnauthorizedHandler({
    refreshTokens,
    onRefreshFailure,
    tokenManager,
  });

  return ky.create({
    prefixUrl: baseUrl,
    ...kyOptions,
    hooks: {
      ...kyOptions.hooks,
      beforeRequest: [beforeRequestHook, ...(kyOptions.hooks?.beforeRequest ?? [])],
      afterResponse: [afterResponseHook, ...(kyOptions.hooks?.afterResponse ?? [])],
    },
  });
}

/**
 * Type for the authenticated Ky instance
 */
export type AuthenticatedKyInstance = KyInstance;
