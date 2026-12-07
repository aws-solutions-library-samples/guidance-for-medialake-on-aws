/**
 * AuthContext - React Context for Authentication
 *
 * Combines Zustand store with IAuthProvider to provide a unified
 * authentication interface for React components.
 */

import { createContext, useContext, useEffect, useCallback, useMemo, type ReactNode } from 'react';
import { endMediaSession } from '@/shared/api/mediaSession';
import type { QueryClient } from '@tanstack/react-query';
import type { IAuthProvider } from '../providers/IAuthProvider';
import { confirmPasswordReset, requestPasswordReset } from '../api/passwordApi';
import type { AuthSession } from '../types';
import {
  useAuthSession,
  useAuthActions,
  useIsAuthenticated,
  type AuthActions,
} from '../store/authStore';
import { clearQueryCache, invalidateAndClearCache } from '../../../lib/queryClient';
import { forgetApiToken } from '@/shared/player/apiAuthentication';
import {
  captureAuthenticatedSessionOwner,
  handleAuthenticatedSessionFailure,
  isAuthSessionOwnerCurrent,
  waitForClaimedSessionFailureCleanup,
} from '../sessionFailure';

/**
 * Auth context value interface
 * Provides session state and action methods to components
 */
export interface AuthContextValue {
  /** Current authentication session state (from Zustand) */
  session: AuthSession;
  /** Whether the user is currently authenticated */
  isAuthenticated: boolean;

  // Authentication actions
  /** Sign in with email and password */
  signIn: (email: string, password: string) => Promise<void>;
  /** Initiate OAuth sign-in flow */
  signInWithOAuth: (provider: string) => Promise<void>;
  /**
   * Handle the OAuth (Hosted UI) callback: validate state, exchange the code
   * for tokens, and establish the session in the store. Throws on failure
   * (e.g. CSRF_ATTACK invalid state) so callers can fail closed.
   */
  handleOAuthCallback: (code: string, state: string) => Promise<void>;
  /** Sign out the current user */
  signOut: () => Promise<void>;
  /** Respond to an authentication challenge (MFA, new password) */
  respondToChallenge: (type: string, response: Record<string, string>) => Promise<void>;

  // Password reset runs through the Media Lake API (`password-reset/*`); changing a
  // signed-in user's password is the Me API's `me/account/change-password`.
  /** Initiate password reset flow */
  initiatePasswordReset: (email: string) => Promise<void>;
  /** Complete password reset with code */
  resetPassword: (email: string, code: string, newPassword: string) => Promise<void>;

  // Token management
  /** Get current access token, optionally forcing refresh */
  getAccessToken: (forceRefresh?: boolean) => Promise<string>;
  /** Force a Cognito token refresh and update the auth store with new claims */
  forceTokenRefreshAndUpdate: () => Promise<void>;

  // Error handling
  /** Clear current error state */
  clearError: () => void;
}

/**
 * Auth context - null by default, set by AuthProvider
 */
const AuthContext = createContext<AuthContextValue | null>(null);

/**
 * Props for AuthProvider component
 */
export interface AuthProviderProps {
  /** Child components */
  children: ReactNode;
  /** Auth provider implementation (e.g., CognitoAuthProvider) */
  provider: IAuthProvider;
  /** Optional QueryClient for cache management on auth state changes */
  queryClient?: QueryClient;
}

/**
 * AuthProvider Component
 *
 * Wraps the application to provide authentication context.
 * Initializes the provider and restores session on mount.
 */
export function AuthProvider({ children, provider, queryClient: qc }: AuthProviderProps) {
  const session = useAuthSession();
  const isAuthenticated = useIsAuthenticated();
  const actions = useAuthActions();

  // Initialize provider and restore session on mount
  useEffect(() => {
    let mounted = true;

    const initializeAuth = async () => {
      actions.setLoading();

      try {
        await provider.initialize();

        if (!mounted) return;

        // Attempt to restore previous session
        const restored = await provider.restoreSession();

        if (!mounted) return;

        if (restored) {
          actions.setAuthenticated(restored.user, restored.tokens);
        } else {
          actions.reset();
        }
      } catch {
        if (!mounted) return;
        actions.reset();
      }
    };

    initializeAuth();

    return () => {
      mounted = false;
    };
  }, [provider, actions]);

  // Create auth actions that integrate provider with store
  const authActions = useAuthActionsWithProvider(provider, actions, qc);

  // Memoize context value
  const contextValue = useMemo<AuthContextValue>(
    () => ({
      session,
      isAuthenticated,
      ...authActions,
    }),
    [session, isAuthenticated, authActions]
  );

  return <AuthContext.Provider value={contextValue}>{children}</AuthContext.Provider>;
}

/**
 * Hook to create auth actions that integrate provider with Zustand store
 */
function useAuthActionsWithProvider(
  provider: IAuthProvider,
  storeActions: AuthActions,
  queryClient?: QueryClient
) {
  const session = useAuthSession();

  /**
   * Sign in with email and password
   *
   * Login Clears Previous Cache
   */
  const signIn = useCallback(
    async (email: string, password: string): Promise<void> => {
      storeActions.setLoading();
      await waitForClaimedSessionFailureCleanup();

      try {
        // This ensures no stale data is preserved across sessions
        if (queryClient) {
          await invalidateAndClearCache(queryClient);
        }

        const result = await provider.signIn(email, password);

        if (result.challenge) {
          // Handle challenge
          if (result.challenge.type === 'MFA') {
            storeActions.setMfaRequired(result.challenge);
          } else if (result.challenge.type === 'NEW_PASSWORD') {
            storeActions.setNewPasswordRequired(result.challenge);
          }
        } else if (result.user && result.tokens) {
          storeActions.setAuthenticated(result.user, result.tokens);
        }
      } catch (error) {
        storeActions.setErrorState(error as import('../types').AuthError);
        throw error;
      }
    },
    [provider, storeActions, queryClient]
  );

  /**
   * Initiate OAuth sign-in flow
   */
  const signInWithOAuth = useCallback(
    async (oauthProvider: string): Promise<void> => {
      storeActions.setLoading();

      try {
        const url = await provider.getOAuthSignInUrl(oauthProvider);
        // Redirect to OAuth provider
        window.location.href = url;
      } catch (error) {
        storeActions.setErrorState(error as import('../types').AuthError);
        throw error;
      }
    },
    [provider, storeActions]
  );

  /**
   * Handle the OAuth (Hosted UI) callback.
   *
   * Validates the state parameter, exchanges the authorization code for tokens
   * via the provider, and transitions the store to AUTHENTICATED. On any
   * failure (invalid/expired state → CSRF_ATTACK, code exchange failure), the
   * store is reset to a clean unauthenticated state (fail closed) and the error
   * is rethrown so the callback route can route back to sign-in.
   */
  const handleOAuthCallback = useCallback(
    async (code: string, state: string): Promise<void> => {
      storeActions.setLoading();

      try {
        // Clear any cached data from previous sessions before establishing a new one.
        if (queryClient) {
          await invalidateAndClearCache(queryClient);
        }

        const result = await provider.handleOAuthCallback(code, state);
        storeActions.setAuthenticated(result.user, result.tokens);
      } catch (error) {
        // Fail closed: never leave a partial/authenticated-looking state.
        storeActions.reset();
        storeActions.setErrorState(error as import('../types').AuthError);
        throw error;
      }
    },
    [provider, storeActions, queryClient]
  );

  /**
   * Sign out the current user
   *
   * Sign-out Cleanup
   */
  const signOut = useCallback(async (): Promise<void> => {
    storeActions.setLoading();
    // Expire the media cookies while the caller is still authenticated (bounded;
    // never throws), so the next person on this browser cannot read this tenant's
    // /media/* with them.
    await endMediaSession();

    try {
      await provider.signOut();
      storeActions.reset();
      // The media player keeps its own copy of the token (Omakase reads headers
      // synchronously); it must not outlive the session.
      forgetApiToken();

      // Clear all cached queries on sign-out
      // This ensures no stale data from the previous session remains
      if (queryClient) {
        clearQueryCache(queryClient);
      }
    } catch (error) {
      // Still reset state and clear cache even if sign-out fails
      storeActions.reset();
      forgetApiToken();
      if (queryClient) {
        clearQueryCache(queryClient);
      }
      throw error;
    }
  }, [provider, storeActions, queryClient]);

  /**
   * Respond to authentication challenge
   */
  const respondToChallenge = useCallback(
    async (type: string, response: Record<string, string>): Promise<void> => {
      const challengeSession = session.challenge?.session || '';
      storeActions.setLoading();

      try {
        const result = await provider.respondToChallenge(type, response, challengeSession);
        storeActions.setAuthenticated(result.user, result.tokens);
      } catch (error) {
        storeActions.setErrorState(error as import('../types').AuthError);
        throw error;
      }
    },
    [provider, storeActions, session.challenge]
  );

  /**
   * Initiate password reset flow
   */
  const initiatePasswordReset = useCallback(
    async (email: string): Promise<void> => {
      try {
        await requestPasswordReset(email);
      } catch (error) {
        storeActions.setErrorState(error as import('../types').AuthError);
        throw error;
      }
    },
    [storeActions]
  );

  /**
   * Complete password reset with code
   */
  const resetPassword = useCallback(
    async (email: string, code: string, newPassword: string): Promise<void> => {
      try {
        await confirmPasswordReset(email, code, newPassword);
      } catch (error) {
        storeActions.setErrorState(error as import('../types').AuthError);
        throw error;
      }
    },
    [storeActions]
  );

  /**
   * Get current access token
   */
  const getAccessToken = useCallback(
    async (forceRefresh = false): Promise<string> => {
      return provider.getAccessToken(forceRefresh);
    },
    [provider]
  );

  /**
   * Force a Cognito token refresh and update the auth store with fresh claims.
   *
   * Used after tenant switch so the JWT contains the updated `custom:tenant_id`
   * claim. Without this, the backend continues using the old tenant context
   * until the token naturally expires (~1 hour).
   */
  const forceTokenRefreshAndUpdate = useCallback(async (): Promise<void> => {
    const owner = captureAuthenticatedSessionOwner(provider);
    if (!owner) return;

    try {
      const result = await provider.refreshTokens();
      if (!isAuthSessionOwnerCurrent(owner)) return;

      if (result.user && result.tokens) {
        storeActions.refreshAuthenticated(result.user, result.tokens);
      } else {
        storeActions.setTokens(result.tokens);
      }
    } catch (error) {
      await handleAuthenticatedSessionFailure({ owner, queryClient });
      throw error;
    }
  }, [provider, storeActions, queryClient]);

  /**
   * Clear current error state
   */
  const clearError = useCallback(() => {
    storeActions.setError(null);
  }, [storeActions]);

  return useMemo(
    () => ({
      signIn,
      signInWithOAuth,
      handleOAuthCallback,
      signOut,
      respondToChallenge,
      initiatePasswordReset,
      resetPassword,
      getAccessToken,
      forceTokenRefreshAndUpdate,
      clearError,
    }),
    [
      signIn,
      signInWithOAuth,
      handleOAuthCallback,
      signOut,
      respondToChallenge,
      initiatePasswordReset,
      resetPassword,
      getAccessToken,
      forceTokenRefreshAndUpdate,
      clearError,
    ]
  );
}

/**
 * Export cache management utilities for use in auth integration
 */
export { clearQueryCache, invalidateAndClearCache } from '../../../lib/queryClient';

/**
 * useAuth Hook
 *
 * Returns the current authentication context value.
 * Must be used within an AuthProvider.
 *
 * @throws Error if used outside of AuthProvider
 */
export function useAuth(): AuthContextValue {
  const context = useContext(AuthContext);

  if (context === null) {
    throw new Error(
      'useAuth must be used within an AuthProvider. ' +
        'Wrap your component tree with <AuthProvider provider={...}>.'
    );
  }

  return context;
}

/**
 * Export the context for advanced use cases (e.g., testing)
 */
export { AuthContext };
