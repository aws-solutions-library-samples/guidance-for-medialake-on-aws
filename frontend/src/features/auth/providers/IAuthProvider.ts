/**
 * IAuthProvider Interface
 *
 * Abstract contract that all authentication providers must implement.
 * This enables the Adapter Pattern for swapping auth providers with minimal disruption.
 */

import type {
  SignInResult,
  OAuthCallbackResult,
  RefreshResult,
  ChallengeResult,
  SessionRestoreResult,
} from '../types';

/**
 * Configuration options for OAuth providers
 */
export interface OAuthProviderConfig {
  /** OAuth provider identifier (e.g., 'google', 'facebook', 'apple') */
  provider: string;
  /** Custom scopes to request */
  scopes?: string[];
  /** Additional provider-specific parameters */
  additionalParams?: Record<string, string>;
}

/**
 * Abstract authentication provider interface.
 *
 * All concrete auth providers (Cognito, Auth0, Okta, etc.) must implement
 * this interface to ensure consistent behavior across the application.
 *
 * The interface follows these principles:
 * - All methods return Promises for async operations
 * - All responses use normalized types (AuthUser, AuthTokens, etc.)
 * - Provider-specific details are abstracted away
 * - Error handling uses standardized AuthError objects
 */
export interface IAuthProvider {
  // Lifecycle Methods

  /**
   * Initialize the auth provider.
   *
   * Called once when the application starts. Performs any necessary setup
   * such as configuring SDKs, establishing connections, etc.
   *
   * @throws AuthError if initialization fails
   */
  initialize(): Promise<void>;

  /**
   * Clean up the auth provider.
   *
   * Called when the provider is being replaced or the application is shutting down.
   * Should release any resources, clear listeners, etc.
   */
  destroy(): Promise<void>;

  // Session Management

  /**
   * Attempt to restore a previous session from storage.
   *
   * Called on application startup to check if a valid session exists.
   * If tokens are expired, should attempt refresh before returning null.
   *
   * @returns The restored session or null if no valid session exists
   * @throws AuthError if restoration fails due to an error (not just missing session)
   */
  restoreSession(): Promise<SessionRestoreResult | null>;

  // Authentication Methods

  /**
   * Sign in with email and password credentials.
   *
   * @param email - User's email address
   * @param password - User's password
   * @returns Sign-in result with user/tokens or a challenge
   * @throws AuthError with code INVALID_CREDENTIALS if credentials are wrong
   * @throws AuthError with code USER_NOT_FOUND if user doesn't exist
   */
  signIn(email: string, password: string): Promise<SignInResult>;

  /**
   * Sign out the current user.
   *
   * Invalidates the refresh token on the backend and clears local tokens.
   * After sign-out, subsequent API calls should fail with 401.
   *
   * @throws AuthError if sign-out fails
   */
  signOut(): Promise<void>;

  // OAuth Methods

  /**
   * Generate the OAuth authorization URL for a provider.
   *
   * The URL includes PKCE parameters and a cryptographically secure state parameter.
   * The state parameter is stored with a 10-minute TTL for validation.
   *
   * @param provider - OAuth provider identifier (e.g., 'google', 'facebook')
   * @returns The authorization URL to redirect the user to
   * @throws AuthError if URL generation fails
   */
  getOAuthSignInUrl(provider: string): Promise<string>;

  /**
   * Handle the OAuth callback after user authorization.
   *
   * Validates the state parameter, exchanges the code for tokens,
   * and returns the normalized user and tokens.
   *
   * @param code - Authorization code from the OAuth provider
   * @param state - State parameter for CSRF validation
   * @returns The authenticated user and tokens
   * @throws AuthError with code CSRF_ATTACK if state validation fails
   * @throws AuthError if token exchange fails
   */
  handleOAuthCallback(code: string, state: string): Promise<OAuthCallbackResult>;

  // Token Management

  /**
   * Refresh the current tokens.
   *
   * Uses the refresh token to obtain new access and ID tokens.
   * Should coordinate with TokenManager to prevent concurrent refreshes.
   *
   * @returns New tokens and optionally updated user info
   * @throws AuthError with code REFRESH_TOKEN_EXPIRED if refresh fails
   */
  refreshTokens(): Promise<RefreshResult>;

  /**
   * Get the current access token, optionally forcing a refresh.
   *
   * If forceRefresh is false and the token is not near expiry, returns cached token.
   * If forceRefresh is true or token is near expiry, refreshes first.
   *
   * @param forceRefresh - Whether to force a token refresh
   * @returns The current valid access token
   * @throws AuthError if no valid token is available
   */
  getAccessToken(forceRefresh?: boolean): Promise<string>;

  // Challenge Response Methods

  /**
   * Respond to an authentication challenge (MFA, new password, etc.).
   *
   * @param type - The challenge type being responded to
   * @param response - The challenge response (e.g., MFA code, new password)
   * @param session - The session token from the original challenge
   * @returns The authenticated user and tokens
   * @throws AuthError with code INVALID_CODE if the response is incorrect
   */
  respondToChallenge(
    type: string,
    response: Record<string, string>,
    session: string
  ): Promise<ChallengeResult>;

  // Password reset and password change are not provider methods: they go through
  // the Media Lake API (features/auth/api/passwordApi.ts, me/account/change-password),
  // so the browser never calls Cognito's password operations.
}

/**
 * Type for the auth provider constructor/factory
 */
export type AuthProviderFactory<TConfig> = (config: TConfig) => IAuthProvider;
