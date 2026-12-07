/**
 * useAuth Hook Property Tests
 *
 * Property-based tests for the useAuth hook
 */

import { describe, it, expect, beforeEach, vi } from 'vitest';
import * as fc from 'fast-check';
import { renderHook, act } from '@testing-library/react';
import { AuthProvider, useAuth } from '../../context/AuthContext';
import { getAuthActions, getAuthSession } from '../../store/authStore';
import type { IAuthProvider } from '../../providers/IAuthProvider';
import type { AuthTokens, AuthChallenge } from '../../types';

// Arbitrary for generating valid AuthUser
const authUserArb = fc.record({
  id: fc.string({ minLength: 1, maxLength: 50 }),
  email: fc.emailAddress(),
  tenantId: fc.string({ minLength: 1, maxLength: 50 }),
  name: fc.option(fc.string({ minLength: 1, maxLength: 100 }), { nil: undefined }),
  teams: fc.array(fc.string({ minLength: 1, maxLength: 50 }), { maxLength: 10 }),
  roles: fc.array(fc.string({ minLength: 1, maxLength: 50 }), { maxLength: 10 }),
  customClaims: fc.dictionary(
    fc.string({ minLength: 1, maxLength: 20 }),
    fc.oneof(fc.string(), fc.integer(), fc.boolean())
  ),
});

// Arbitrary for generating valid AuthTokens
const authTokensArb = fc
  .record({
    accessToken: fc.string({ minLength: 10, maxLength: 100 }),
    idToken: fc.option(fc.string({ minLength: 10, maxLength: 100 }), { nil: undefined }),
    refreshToken: fc.option(fc.string({ minLength: 10, maxLength: 100 }), { nil: undefined }),
    expiresIn: fc.integer({ min: 60, max: 86400 }),
    tokenType: fc.constant('Bearer' as const),
    issuedAt: fc.integer({ min: 1000000000, max: 2000000000 }),
  })
  .map((record): AuthTokens => ({
    ...record,
    idToken: record.idToken,
    refreshToken: record.refreshToken,
  }));

// Arbitrary for generating MFA challenge
const mfaChallengeArb: fc.Arbitrary<AuthChallenge> = fc.record({
  type: fc.constant('MFA' as const),
  session: fc.string({ minLength: 10, maxLength: 100 }),
  metadata: fc.dictionary(
    fc.string({ minLength: 1, maxLength: 20 }),
    fc.oneof(fc.string(), fc.integer(), fc.boolean())
  ),
});

/**
 * Create a mock auth provider for testing
 */
function createMockProvider(): IAuthProvider {
  return {
    initialize: async () => {},
    destroy: async () => {},
    restoreSession: async () => null,
    signIn: async () => ({ user: undefined, tokens: undefined }),
    signOut: async () => {},
    getOAuthSignInUrl: async () => 'https://example.com/oauth',
    handleOAuthCallback: async () => {
      throw new Error('Not implemented');
    },
    refreshTokens: async () => {
      throw new Error('Not implemented');
    },
    getAccessToken: async () => 'mock-token',
    respondToChallenge: async () => {
      throw new Error('Not implemented');
    },
  };
}

/**
 * Wrapper component for testing useAuth hook
 */
function createWrapper(provider: IAuthProvider) {
  return function Wrapper({ children }: { children: React.ReactNode }) {
    return <AuthProvider provider={provider}>{children}</AuthProvider>;
  };
}

describe('useAuth Hook Property Tests', () => {
  beforeEach(() => {
    // Reset store to initial state before each test
    getAuthActions().reset();
  });

  /**
   * useAuth Returns Session State
   *
   * For any call to useAuth within AuthProvider, the returned session SHALL equal
   * the current Zustand store session state.
   */
  describe('useAuth Returns Session State', () => {
    it('useAuth returns session that matches Zustand store state', async () => {
      await fc.assert(
        fc.asyncProperty(authUserArb, authTokensArb, async (user, tokens) => {
          const mockProvider = createMockProvider();
          const wrapper = createWrapper(mockProvider);

          const { result } = renderHook(() => useAuth(), { wrapper });

          // Wait for initialization to complete
          await act(async () => {
            await new Promise((resolve) => setTimeout(resolve, 10));
          });

          // Update store directly
          act(() => {
            getAuthActions().setAuthenticated(user, tokens);
          });

          // Verify useAuth returns the same session as the store
          const storeSession = getAuthSession();
          expect(result.current.session).toEqual(storeSession);
          expect(result.current.session.user).toEqual(user);
          expect(result.current.session.tokens).toEqual(tokens);
          expect(result.current.session.status).toBe('AUTHENTICATED');
          expect(result.current.isAuthenticated).toBe(true);

          // Reset for next iteration
          act(() => {
            getAuthActions().reset();
          });
        }),
        { numRuns: 100 }
      );
    });

    it('useAuth reflects unauthenticated state from store', async () => {
      const mockProvider = createMockProvider();
      const wrapper = createWrapper(mockProvider);

      const { result } = renderHook(() => useAuth(), { wrapper });

      // Wait for initialization
      await act(async () => {
        await new Promise((resolve) => setTimeout(resolve, 10));
      });

      // Verify initial unauthenticated state
      const storeSession = getAuthSession();
      expect(result.current.session).toEqual(storeSession);
      expect(result.current.session.status).toBe('UNAUTHENTICATED');
      expect(result.current.isAuthenticated).toBe(false);
      expect(result.current.session.user).toBeNull();
      expect(result.current.session.tokens).toBeNull();
    });

    it('useAuth reflects challenge state from store', async () => {
      await fc.assert(
        fc.asyncProperty(mfaChallengeArb, async (challenge) => {
          const mockProvider = createMockProvider();
          const wrapper = createWrapper(mockProvider);

          const { result } = renderHook(() => useAuth(), { wrapper });

          // Wait for initialization
          await act(async () => {
            await new Promise((resolve) => setTimeout(resolve, 10));
          });

          // Set MFA required state
          act(() => {
            getAuthActions().setMfaRequired(challenge);
          });

          // Verify useAuth returns the same session
          const storeSession = getAuthSession();
          expect(result.current.session).toEqual(storeSession);
          expect(result.current.session.status).toBe('MFA_REQUIRED');
          expect(result.current.session.challenge).toEqual(challenge);
          expect(result.current.isAuthenticated).toBe(false);

          // Reset for next iteration
          act(() => {
            getAuthActions().reset();
          });
        }),
        { numRuns: 100 }
      );
    });

    it('useAuth session updates when store changes', async () => {
      await fc.assert(
        fc.asyncProperty(
          authUserArb,
          authTokensArb,
          fc.array(fc.constantFrom('AUTHENTICATED', 'UNAUTHENTICATED', 'MFA_REQUIRED', 'LOADING'), {
            minLength: 1,
            maxLength: 5,
          }),
          async (user, tokens, statusSequence) => {
            const mockProvider = createMockProvider();
            const wrapper = createWrapper(mockProvider);

            const { result } = renderHook(() => useAuth(), { wrapper });

            // Wait for initialization
            await act(async () => {
              await new Promise((resolve) => setTimeout(resolve, 10));
            });

            // Apply each status change and verify sync
            for (const status of statusSequence) {
              act(() => {
                const actions = getAuthActions();
                switch (status) {
                  case 'AUTHENTICATED':
                    actions.setAuthenticated(user, tokens);
                    break;
                  case 'UNAUTHENTICATED':
                    actions.reset();
                    break;
                  case 'MFA_REQUIRED':
                    actions.setMfaRequired({
                      type: 'MFA',
                      session: 'test-session',
                      metadata: {},
                    });
                    break;
                  case 'LOADING':
                    actions.setLoading();
                    break;
                }
              });

              // Verify sync after each change
              const storeSession = getAuthSession();
              expect(result.current.session.status).toBe(storeSession.status);
            }

            // Reset for next iteration
            act(() => {
              getAuthActions().reset();
            });
          }
        ),
        { numRuns: 100 }
      );
    });
  });

  /**
   * Test that useAuth throws when used outside AuthProvider
   */
  describe('useAuth throws outside AuthProvider', () => {
    it('throws descriptive error when used outside AuthProvider', () => {
      // Suppress console.error for this test
      const consoleSpy = vi.spyOn(console, 'error').mockImplementation(() => {});

      expect(() => {
        renderHook(() => useAuth());
      }).toThrow('useAuth must be used within an AuthProvider');

      consoleSpy.mockRestore();
    });
  });
});
