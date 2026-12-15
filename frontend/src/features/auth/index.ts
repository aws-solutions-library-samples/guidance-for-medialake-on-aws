/**
 * Auth Feature - Public Exports
 *
 * This module provides the authentication abstraction layer for the application.
 * Internal implementation details (TokenManager, encryption, direct store access)
 * should be imported directly from their source files when needed.
 */

// Types
export type {
  AuthTokens,
  AuthUser,
  AuthErrorCode,
  AuthError,
  AuthChallengeType,
  AuthChallenge,
  AuthSessionStatus,
  AuthSession,
  SignInResult,
  OAuthCallbackResult,
  RefreshResult,
  ChallengeResult,
  SessionRestoreResult,
} from './types';

export { isAuthError, createAuthError } from './types';

// Provider Interface
export type {
  IAuthProvider,
  OAuthProviderConfig,
  AuthProviderFactory,
  AuthProviderType,
} from './providers';
export { CognitoAuthProvider, createAuthProvider } from './providers';
export type { CognitoProviderConfig } from './providers/CognitoAuthProvider';

// Auth Store (public hooks only)
export {
  useAuthSession,
  useAuthSessionGeneration,
  useAuthActions,
  useIsAuthenticated,
  useAuthStatus,
  useAuthUser,
  useAuthTokens,
  useAuthError,
  useAuthChallenge,
  useIsAuthLoading,
  useIsMfaRequired,
  useIsNewPasswordRequired,
} from './store';
export type { AuthActions, AuthState } from './store';

// Auth Context
export {
  AuthProvider,
  useAuth,
  AuthContext,
  clearQueryCache,
  invalidateAndClearCache,
} from './context';
export type { AuthContextValue, AuthProviderProps } from './context';

// Authenticated HTTP Client
export { createAuthKy, createTokenInjectionHook, createUnauthorizedHandler } from './api';
export type { AuthKyConfig, AuthenticatedKyInstance } from './api';

// Redirect URL Utilities
export {
  isValidRedirectUrl,
  getRedirectUrl,
  createLoginUrl,
  getCurrentPath,
  saveOAuthRedirect,
  takeOAuthRedirect,
} from './utils';

// UI Components
export { AuthLoadingScreen, AuthStateWatcher } from './components';
