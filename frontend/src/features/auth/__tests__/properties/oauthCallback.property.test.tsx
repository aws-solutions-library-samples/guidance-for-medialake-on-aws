/**
 * OAuth Callback Property Tests
 *
 * Covers the Hosted UI callback path exposed through the auth context:
 * `handleOAuthCallback` establishes a session on success and fails closed
 * (resets to a clean unauthenticated state + rethrows) on any failure such as
 * an invalid/expired `state` (CSRF_ATTACK).
 *
 * Covers the session established via the callback and the fail-closed path.
 */

import { describe, it, expect, beforeEach } from 'vitest';
import * as fc from 'fast-check';
import { renderHook, act } from '@testing-library/react';
import { AuthProvider, useAuth } from '../../context/AuthContext';
import { getAuthActions, getAuthSession } from '../../store/authStore';
import type { IAuthProvider } from '../../providers/IAuthProvider';
import type { AuthTokens, AuthUser, OAuthCallbackResult } from '../../types';
import { createAuthError } from '../../types';

const authUserArb: fc.Arbitrary<AuthUser> = fc.record({
  id: fc.string({ minLength: 1, maxLength: 50 }),
  email: fc.emailAddress(),
  tenantId: fc.string({ minLength: 1, maxLength: 50 }),
  name: fc.option(fc.string({ minLength: 1, maxLength: 100 }), { nil: undefined }),
  teams: fc.array(fc.string({ minLength: 1, maxLength: 50 }), { maxLength: 5 }),
  roles: fc.array(fc.string({ minLength: 1, maxLength: 50 }), { maxLength: 5 }),
  customClaims: fc.constant({}),
});

const authTokensArb: fc.Arbitrary<AuthTokens> = fc.record({
  accessToken: fc.string({ minLength: 10, maxLength: 100 }),
  idToken: fc.string({ minLength: 10, maxLength: 100 }),
  refreshToken: fc.option(fc.string({ minLength: 10, maxLength: 100 }), { nil: undefined }),
  expiresIn: fc.integer({ min: 60, max: 86400 }),
  tokenType: fc.constant('Bearer' as const),
  issuedAt: fc.integer({ min: 1000000000, max: 2000000000 }),
});

/**
 * Build a mock provider whose handleOAuthCallback resolves or rejects on demand.
 */
function createMockProvider(
  onCallback: (code: string, state: string) => Promise<OAuthCallbackResult>
): IAuthProvider {
  return {
    initialize: async () => {},
    destroy: async () => {},
    restoreSession: async () => null,
    signIn: async () => ({ user: undefined, tokens: undefined }),
    signOut: async () => {},
    getOAuthSignInUrl: async () => 'https://example.com/oauth',
    handleOAuthCallback: onCallback,
    refreshTokens: async () => {
      throw new Error('Not implemented');
    },
    getAccessToken: async () => 'mock-token',
    respondToChallenge: async () => {
      throw new Error('Not implemented');
    },
  };
}

function createWrapper(provider: IAuthProvider) {
  return function Wrapper({ children }: { children: React.ReactNode }) {
    return <AuthProvider provider={provider}>{children}</AuthProvider>;
  };
}

describe('OAuth Callback (handleOAuthCallback via context)', () => {
  beforeEach(() => {
    getAuthActions().reset();
  });

  it('establishes an AUTHENTICATED session on successful code exchange', async () => {
    await fc.assert(
      fc.asyncProperty(authUserArb, authTokensArb, async (user, tokens) => {
        const provider = createMockProvider(async () => ({ user, tokens }));
        const wrapper = createWrapper(provider);
        const { result } = renderHook(() => useAuth(), { wrapper });

        await act(async () => {
          await new Promise((r) => setTimeout(r, 10));
        });

        await act(async () => {
          await result.current.handleOAuthCallback('auth-code', 'valid-state');
        });

        const session = getAuthSession();
        expect(session.status).toBe('AUTHENTICATED');
        expect(session.user).toEqual(user);
        expect(session.tokens).toEqual(tokens);
        expect(session.error).toBeNull();

        act(() => {
          getAuthActions().reset();
        });
      }),
      { numRuns: 100 }
    );
  });

  it('fails closed on invalid state (CSRF_ATTACK): no session, error set, rethrows', async () => {
    const provider = createMockProvider(async () => {
      throw createAuthError('CSRF_ATTACK', 'Invalid or expired state parameter');
    });
    const wrapper = createWrapper(provider);
    const { result } = renderHook(() => useAuth(), { wrapper });

    await act(async () => {
      await new Promise((r) => setTimeout(r, 10));
    });

    // Pretend a stale authenticated state existed before the callback ran.
    act(() => {
      getAuthActions().setAuthenticated(
        {
          id: 'stale',
          email: 'stale@example.com',
          tenantId: 'default',
          teams: [],
          roles: [],
          customClaims: {},
        },
        {
          accessToken: 'stale-token',
          expiresIn: 3600,
          tokenType: 'Bearer',
          issuedAt: 1700000000,
        }
      );
    });

    let threw = false;
    await act(async () => {
      try {
        await result.current.handleOAuthCallback('auth-code', 'bad-state');
      } catch {
        threw = true;
      }
    });

    expect(threw).toBe(true);
    const session = getAuthSession();
    // Fail closed: never authenticated, no stale user/tokens retained.
    expect(session.status).not.toBe('AUTHENTICATED');
    expect(session.user).toBeNull();
    expect(session.tokens).toBeNull();
    expect(session.error?.code).toBe('CSRF_ATTACK');
  });
});
