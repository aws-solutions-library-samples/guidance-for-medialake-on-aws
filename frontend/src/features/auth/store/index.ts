/**
 * Auth Store - Public Exports
 */

export {
  // Hooks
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
  // Non-hook API
  getAuthSession,
  getAuthSessionGeneration,
  getAuthActions,
  subscribeToAuthSession,
  // Constants
  INITIAL_AUTH_SESSION,
} from './authStore';

export type { AuthActions, AuthState } from './authStore';
