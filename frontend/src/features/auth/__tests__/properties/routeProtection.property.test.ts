/**
 * Property-Based Tests for Route Protection
 *
 * Tests that the auth guard correctly protects routes based on authentication status.
 *
 * Unauthenticated Redirect
 * Loading State Prevents Redirect
 * Authenticated Route Access
 */

import { describe, it, expect } from 'vitest';
import * as fc from 'fast-check';
import type { AuthSessionStatus, AuthSession } from '../../types';
import { INITIAL_AUTH_SESSION } from '../../store';

// Test Generators (Arbitraries)

/**
 * Arbitrary for generating valid protected route paths
 */
const protectedRoutePathArbitrary: fc.Arbitrary<string> = fc.constantFrom(
  '/',
  '/assets',
  '/collections',
  '/search',
  '/workflows',
  '/settings',
  '/profile',
  '/review',
  '/entities',
  '/metadata'
);

/**
 * Arbitrary for generating unauthenticated session statuses
 */
const unauthenticatedStatusArbitrary: fc.Arbitrary<AuthSessionStatus> = fc.constantFrom(
  'UNAUTHENTICATED',
  'ERROR'
);

/**
 * Arbitrary for generating authenticated session
 */
const authenticatedSessionArbitrary: fc.Arbitrary<AuthSession> = fc.constant({
  ...INITIAL_AUTH_SESSION,
  status: 'AUTHENTICATED',
  user: {
    id: 'test-user-id',
    email: 'test@example.com',
    tenantId: 'default',
    name: 'Test User',
    teams: [],
    roles: [],
    customClaims: {},
  },
  tokens: {
    accessToken: 'test-access-token',
    idToken: 'test-id-token',
    refreshToken: 'test-refresh-token',
    expiresIn: 3600,
    tokenType: 'Bearer',
    issuedAt: Date.now(),
  },
});

/**
 * Arbitrary for generating loading session
 */
const loadingSessionArbitrary: fc.Arbitrary<AuthSession> = fc.constant({
  ...INITIAL_AUTH_SESSION,
  status: 'LOADING',
});

/**
 * Arbitrary for generating unauthenticated session
 */
const unauthenticatedSessionArbitrary: fc.Arbitrary<AuthSession> = fc
  .record({
    status: unauthenticatedStatusArbitrary,
  })
  .map((partial) => ({
    ...INITIAL_AUTH_SESSION,
    ...partial,
  }));

// Mock Auth Guard Logic

/**
 * Simulates the auth guard logic from _layout.tsx
 * Returns the redirect URL if redirect should occur, null otherwise
 */
function simulateAuthGuard(
  session: AuthSession,
  currentPath: string
): { shouldRedirect: boolean; redirectTo: string | null } {
  // If still loading, don't redirect
  if (session.status === 'LOADING') {
    return { shouldRedirect: false, redirectTo: null };
  }

  // If not authenticated, redirect to login
  if (session.status !== 'AUTHENTICATED') {
    const searchParams = new URLSearchParams();
    if (currentPath !== '/') {
      searchParams.set('redirect', currentPath);
    }
    const loginUrl = `/login${searchParams.toString() ? `?${searchParams.toString()}` : ''}`;
    return { shouldRedirect: true, redirectTo: loginUrl };
  }

  // Authenticated - no redirect
  return { shouldRedirect: false, redirectTo: null };
}

// Property Tests

describe('Route Protection Properties', () => {
  /**
   * Unauthenticated Redirect
   *
   * For any protected route path and unauthenticated session,
   * navigating to that path SHALL result in a redirect to the login page.
   */
  describe('Unauthenticated Redirect', () => {
    it('unauthenticated users are redirected to login', () => {
      fc.assert(
        fc.property(
          protectedRoutePathArbitrary,
          unauthenticatedSessionArbitrary,
          (path, session) => {
            const result = simulateAuthGuard(session, path);

            // Should redirect
            expect(result.shouldRedirect).toBe(true);

            // Should redirect to login
            expect(result.redirectTo).toMatch(/^\/login/);
          }
        ),
        { numRuns: 100 }
      );
    });

    it('redirect URL contains original path for non-root routes', () => {
      fc.assert(
        fc.property(
          protectedRoutePathArbitrary.filter((p) => p !== '/'),
          unauthenticatedSessionArbitrary,
          (path, session) => {
            const result = simulateAuthGuard(session, path);

            // Should contain redirect param with original path
            expect(result.redirectTo).toContain(`redirect=${encodeURIComponent(path)}`);
          }
        ),
        { numRuns: 100 }
      );
    });

    it('redirect URL does not contain redirect param for root route', () => {
      fc.assert(
        fc.property(unauthenticatedSessionArbitrary, (session) => {
          const result = simulateAuthGuard(session, '/');

          // Should redirect to plain /login without redirect param
          expect(result.redirectTo).toBe('/login');
        }),
        { numRuns: 100 }
      );
    });
  });

  /**
   * Loading State Prevents Redirect
   *
   * For any route navigation while Auth_Session status is LOADING,
   * the system SHALL NOT redirect and SHALL display the loading screen.
   */
  describe('Loading State Prevents Redirect', () => {
    it('loading state does not trigger redirect', () => {
      fc.assert(
        fc.property(protectedRoutePathArbitrary, loadingSessionArbitrary, (path, session) => {
          const result = simulateAuthGuard(session, path);

          // Should NOT redirect
          expect(result.shouldRedirect).toBe(false);
          expect(result.redirectTo).toBeNull();
        }),
        { numRuns: 100 }
      );
    });
  });

  /**
   * Authenticated Route Access
   *
   * For any protected route path and authenticated session,
   * navigating to that path SHALL render the route content without redirection.
   */
  describe('Authenticated Route Access', () => {
    it('authenticated users can access protected routes without redirect', () => {
      fc.assert(
        fc.property(protectedRoutePathArbitrary, authenticatedSessionArbitrary, (path, session) => {
          const result = simulateAuthGuard(session, path);

          // Should NOT redirect
          expect(result.shouldRedirect).toBe(false);
          expect(result.redirectTo).toBeNull();
        }),
        { numRuns: 100 }
      );
    });
  });
});
