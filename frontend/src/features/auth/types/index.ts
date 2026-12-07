/**
 * Auth Feature - Type Definitions
 *
 * Core types for the authentication abstraction layer.
 * These types define the contract between the application and any auth provider.
 */

/**
 * Authentication tokens returned by the auth provider
 */
export interface AuthTokens {
  /** JWT access token for API authorization */
  accessToken: string;
  /** JWT ID token containing user claims (optional for some providers) */
  idToken?: string;
  /** Refresh token for obtaining new access tokens */
  refreshToken?: string;
  /** Token lifetime in seconds */
  expiresIn: number;
  /** Token type, typically 'Bearer' */
  tokenType: 'Bearer' | string;
  /** Unix timestamp when the token was issued */
  issuedAt: number;
}

/**
 * Normalized user object extracted from auth provider responses
 */
export interface AuthUser {
  /** Unique user identifier */
  id: string;
  /** User's email address */
  email: string;
  /** User's tenant identifier from custom:tenant_id claim */
  tenantId: string;
  /** User's display name */
  name?: string;
  /** The user's team ids in the active tenant, from the custom:teams claim. */
  teams: string[];
  /** @deprecated Always empty. `custom:role` was removed; authorization uses scopes (custom:permissions). */
  roles: string[];
  /** Additional custom claims from the token */
  customClaims: Record<string, unknown>;
}

/**
 * Standard error codes for authentication operations
 */
export type AuthErrorCode =
  | 'INVALID_CREDENTIALS'
  | 'USER_NOT_FOUND'
  | 'MFA_REQUIRED'
  | 'NEW_PASSWORD_REQUIRED'
  | 'REFRESH_TOKEN_EXPIRED'
  | 'NETWORK_ERROR'
  | 'CSRF_ATTACK'
  | 'SESSION_EXPIRED'
  | 'UNAUTHORIZED'
  | 'INVALID_CODE'
  | 'UNKNOWN_ERROR';

/**
 * Structured error object for authentication failures
 */
export interface AuthError {
  /** Standard error code for programmatic handling */
  code: AuthErrorCode;
  /** Technical error message for debugging */
  message: string;
  /** Additional error details (provider-specific) */
  details?: unknown;
  /** Whether the operation can be retried */
  isRetryable: boolean;
  /** User-friendly message safe to display in UI */
  userFacingMessage: string;
}

/**
 * Challenge types that may be returned during authentication
 */
export type AuthChallengeType = 'MFA' | 'NEW_PASSWORD' | 'DEVICE_CONFIRMATION';

/**
 * Challenge response object for multi-step authentication flows
 */
export interface AuthChallenge {
  /** Type of challenge required */
  type: AuthChallengeType;
  /** Session token for continuing the challenge flow */
  session: string;
  /** Additional metadata about the challenge */
  metadata: Record<string, unknown>;
}

/**
 * Possible states of the authentication session
 */
export type AuthSessionStatus =
  | 'UNAUTHENTICATED'
  | 'AUTHENTICATED'
  | 'LOADING'
  | 'MFA_REQUIRED'
  | 'NEW_PASSWORD_REQUIRED'
  | 'ERROR';

/**
 * Complete authentication session state
 */
export interface AuthSession {
  /** Current authenticated user, null if not authenticated */
  user: AuthUser | null;
  /** Current authentication tokens, null if not authenticated */
  tokens: AuthTokens | null;
  /** Current session status */
  status: AuthSessionStatus;
  /** Current error if status is ERROR */
  error: AuthError | null;
  /** Current challenge if status is MFA_REQUIRED or NEW_PASSWORD_REQUIRED */
  challenge: AuthChallenge | null;
}

/**
 * Result of a successful sign-in operation
 */
export interface SignInResult {
  /** Authenticated user (present on success without challenge) */
  user?: AuthUser;
  /** Authentication tokens (present on success without challenge) */
  tokens?: AuthTokens;
  /** Challenge requiring additional user input */
  challenge?: AuthChallenge;
}

/**
 * Result of a successful OAuth callback
 */
export interface OAuthCallbackResult {
  /** Authenticated user */
  user: AuthUser;
  /** Authentication tokens */
  tokens: AuthTokens;
}

/**
 * Result of a successful token refresh
 */
export interface RefreshResult {
  /** New authentication tokens */
  tokens: AuthTokens;
  /** Updated user info (if available) */
  user?: AuthUser;
}

/**
 * Result of a successful challenge response
 */
export interface ChallengeResult {
  /** Authenticated user */
  user: AuthUser;
  /** Authentication tokens */
  tokens: AuthTokens;
}

/**
 * Result of session restoration
 */
export interface SessionRestoreResult {
  /** Restored user */
  user: AuthUser;
  /** Restored tokens */
  tokens: AuthTokens;
}

/**
 * Type guard to check if a value is an AuthError
 */
export function isAuthError(value: unknown): value is AuthError {
  if (typeof value !== 'object' || value === null) {
    return false;
  }
  const obj = value as Record<string, unknown>;
  return (
    typeof obj.code === 'string' &&
    typeof obj.message === 'string' &&
    typeof obj.isRetryable === 'boolean' &&
    typeof obj.userFacingMessage === 'string'
  );
}

/**
 * Creates a standardized AuthError from various error sources
 */
export function createAuthError(
  code: AuthErrorCode,
  message: string,
  options?: {
    details?: unknown;
    isRetryable?: boolean;
    userFacingMessage?: string;
  }
): AuthError {
  const defaultMessages: Record<AuthErrorCode, string> = {
    INVALID_CREDENTIALS: 'The email or password you entered is incorrect.',
    USER_NOT_FOUND: 'No account found with this email address.',
    MFA_REQUIRED: 'Please enter your verification code.',
    NEW_PASSWORD_REQUIRED: 'Please set a new password to continue.',
    REFRESH_TOKEN_EXPIRED: 'Your session has expired. Please sign in again.',
    NETWORK_ERROR: 'Unable to connect. Please check your internet connection.',
    CSRF_ATTACK: 'Security validation failed. Please try again.',
    SESSION_EXPIRED: 'Your session has expired. Please sign in again.',
    UNAUTHORIZED: 'You are not authorized to perform this action.',
    INVALID_CODE: 'The code you entered is invalid or has expired.',
    UNKNOWN_ERROR: 'An unexpected error occurred. Please try again.',
  };

  const retryableCodes: AuthErrorCode[] = ['NETWORK_ERROR', 'UNAUTHORIZED'];

  return {
    code,
    message,
    details: options?.details,
    isRetryable: options?.isRetryable ?? retryableCodes.includes(code),
    userFacingMessage: options?.userFacingMessage ?? defaultMessages[code],
  };
}
