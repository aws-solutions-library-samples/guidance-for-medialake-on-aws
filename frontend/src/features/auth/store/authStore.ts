/**
 * Auth Store - Zustand State Management
 *
 * Manages authentication session state including user, tokens, and session status.
 * This store is the source of truth for client-side auth state.
 */

import { create } from 'zustand';
import { subscribeWithSelector } from 'zustand/middleware';
import type {
  AuthSession,
  AuthSessionStatus,
  AuthUser,
  AuthTokens,
  AuthError,
  AuthChallenge,
} from '../types';

/**
 * Initial session state - loading until auth provider restores session
 *
 * Starts as LOADING (not UNAUTHENTICATED) so that route guards in
 * _layout.tsx allow the route through while the AuthProvider restores
 * the session. Without this, a page refresh on a deep link (e.g.
 * /assets/123) would see UNAUTHENTICATED before the provider has a
 * chance to call restoreSession(), causing a redirect to /login.
 */
export const INITIAL_AUTH_SESSION: AuthSession = {
  user: null,
  tokens: null,
  status: 'LOADING',
  error: null,
  challenge: null,
};

/**
 * Auth store actions interface
 */
export interface AuthActions {
  /** Set the current user */
  setUser: (user: AuthUser | null) => void;
  /** Set the current tokens */
  setTokens: (tokens: AuthTokens | null) => void;
  /** Set the session status */
  setStatus: (status: AuthSessionStatus) => void;
  /** Set the current error */
  setError: (error: AuthError | null) => void;
  /** Set the current challenge */
  setChallenge: (challenge: AuthChallenge | null) => void;
  /** Reset session to initial unauthenticated state */
  reset: () => void;
  /** Set complete session state at once */
  setSession: (session: Partial<AuthSession>) => void;
  /** Transition to a newly authenticated logical session. */
  setAuthenticated: (user: AuthUser, tokens: AuthTokens) => void;
  /** Refresh user/tokens without replacing the current logical session. */
  refreshAuthenticated: (user: AuthUser, tokens: AuthTokens) => void;
  /** Transition to MFA required state with challenge */
  setMfaRequired: (challenge: AuthChallenge) => void;
  /** Transition to new password required state with challenge */
  setNewPasswordRequired: (challenge: AuthChallenge) => void;
  /** Transition to error state */
  setErrorState: (error: AuthError) => void;
  /** Transition to loading state */
  setLoading: () => void;
}

/**
 * Auth store state interface
 */
export interface AuthState {
  /** Current authentication session */
  session: AuthSession;
  /** Monotonic identity for the current logical authenticated session. */
  sessionGeneration: number;
}

/**
 * Complete auth store type
 */
type AuthStore = AuthState & { actions: AuthActions };

/**
 * Internal Zustand store - not exported directly
 */
const useAuthStoreInternal = create<AuthStore>()(
  subscribeWithSelector((set) => ({
    // Initial state
    session: INITIAL_AUTH_SESSION,
    sessionGeneration: 0,

    // Actions namespace
    actions: {
      setUser: (user) => {
        set((state) => ({
          session: { ...state.session, user },
        }));
      },

      setTokens: (tokens) => {
        set((state) => ({
          session: { ...state.session, tokens },
        }));
      },

      setStatus: (status) => {
        set((state) => ({
          session: { ...state.session, status },
        }));
      },

      setError: (error) => {
        set((state) => ({
          session: { ...state.session, error },
        }));
      },

      setChallenge: (challenge) => {
        set((state) => ({
          session: { ...state.session, challenge },
        }));
      },

      reset: () => {
        set({
          session: {
            user: null,
            tokens: null,
            status: 'UNAUTHENTICATED',
            error: null,
            challenge: null,
          },
        });
      },

      setSession: (sessionUpdate) => {
        set((state) => ({
          session: { ...state.session, ...sessionUpdate },
        }));
      },

      /**
       * Transition to authenticated state
       * Clears any existing error or challenge
       */
      setAuthenticated: (user, tokens) => {
        set((state) => ({
          sessionGeneration: state.sessionGeneration + 1,
          session: {
            user,
            tokens,
            status: 'AUTHENTICATED',
            error: null,
            challenge: null,
          },
        }));
      },

      refreshAuthenticated: (user, tokens) => {
        set({
          session: {
            user,
            tokens,
            status: 'AUTHENTICATED',
            error: null,
            challenge: null,
          },
        });
      },

      /**
       * Transition to MFA required state
       */
      setMfaRequired: (challenge) => {
        set((state) => ({
          session: {
            ...state.session,
            status: 'MFA_REQUIRED',
            challenge,
            error: null,
          },
        }));
      },

      /**
       * Transition to new password required state
       */
      setNewPasswordRequired: (challenge) => {
        set((state) => ({
          session: {
            ...state.session,
            status: 'NEW_PASSWORD_REQUIRED',
            challenge,
            error: null,
          },
        }));
      },

      /**
       * Transition to error state
       */
      setErrorState: (error) => {
        set((state) => ({
          session: {
            ...state.session,
            status: 'ERROR',
            error,
          },
        }));
      },

      /**
       * Transition to loading state
       */
      setLoading: () => {
        set((state) => ({
          session: {
            ...state.session,
            status: 'LOADING',
            error: null,
          },
        }));
      },
    },
  }))
);

// PUBLIC API - Atomic Selectors (never export store directly)

/**
 * Get the complete auth session state
 */
export const useAuthSession = () => useAuthStoreInternal((state) => state.session);

/** Get the logical authenticated-session generation. */
export const useAuthSessionGeneration = () =>
  useAuthStoreInternal((state) => state.sessionGeneration);

/**
 * Get auth actions for state mutations
 */
export const useAuthActions = () => useAuthStoreInternal((state) => state.actions);

/**
 * Check if user is currently authenticated
 */
export const useIsAuthenticated = () =>
  useAuthStoreInternal((state) => state.session.status === 'AUTHENTICATED');

/**
 * Get current session status
 */
export const useAuthStatus = () => useAuthStoreInternal((state) => state.session.status);

/**
 * Get current authenticated user (null if not authenticated)
 */
export const useAuthUser = () => useAuthStoreInternal((state) => state.session.user);

/**
 * Get current auth tokens (null if not authenticated)
 */
export const useAuthTokens = () => useAuthStoreInternal((state) => state.session.tokens);

/**
 * Get current auth error (null if no error)
 */
export const useAuthError = () => useAuthStoreInternal((state) => state.session.error);

/**
 * Get current auth challenge (null if no challenge)
 */
export const useAuthChallenge = () => useAuthStoreInternal((state) => state.session.challenge);

/**
 * Check if auth is in loading state
 */
export const useIsAuthLoading = () =>
  useAuthStoreInternal((state) => state.session.status === 'LOADING');

/**
 * Check if MFA is required
 */
export const useIsMfaRequired = () =>
  useAuthStoreInternal((state) => state.session.status === 'MFA_REQUIRED');

/**
 * Check if new password is required
 */
export const useIsNewPasswordRequired = () =>
  useAuthStoreInternal((state) => state.session.status === 'NEW_PASSWORD_REQUIRED');

// NON-HOOK API - For use outside React components

/**
 * Get current session state (non-hook version for use outside components)
 */
export const getAuthSession = () => useAuthStoreInternal.getState().session;

/** Get the logical authenticated-session generation outside React. */
export const getAuthSessionGeneration = () => useAuthStoreInternal.getState().sessionGeneration;

/**
 * Get auth actions (non-hook version for use outside components)
 */
export const getAuthActions = () => useAuthStoreInternal.getState().actions;

/**
 * Subscribe to auth session changes
 */
export const subscribeToAuthSession = (
  listener: (session: AuthSession, prevSession: AuthSession) => void
) => {
  return useAuthStoreInternal.subscribe((state) => state.session, listener);
};
