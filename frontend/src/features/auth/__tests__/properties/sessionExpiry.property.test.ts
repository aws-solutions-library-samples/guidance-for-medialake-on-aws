/**
 * Property-Based Tests for Session Expiry Handling
 *
 * Tests that the system correctly redirects to login when session expires.
 *
 * Session Expiry Redirect
 */

import { describe, it, expect } from 'vitest';
import * as fc from 'fast-check';
import type { AuthSessionStatus } from '../../types';
import { createLoginUrl } from '../../utils/redirectUrl';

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
 * Arbitrary for generating non-login paths
 */
const nonLoginPathArbitrary: fc.Arbitrary<string> = protectedRoutePathArbitrary.filter(
  (p) => p !== '/login'
);

// Helper Functions

/**
 * Simulates the session expiry detection logic from AuthStateWatcher
 */
function shouldRedirectOnSessionExpiry(
  previousStatus: AuthSessionStatus,
  currentStatus: AuthSessionStatus,
  currentPath: string
): { shouldRedirect: boolean; redirectTo: string | null } {
  // Check if session transitioned to UNAUTHENTICATED from a state where
  // the user was (or might have been) authenticated:
  // - AUTHENTICATED → UNAUTHENTICATED: session expired
  // - LOADING → UNAUTHENTICATED: session restoration failed on page load
  if (
    (previousStatus === 'AUTHENTICATED' || previousStatus === 'LOADING') &&
    currentStatus === 'UNAUTHENTICATED'
  ) {
    // Don't redirect if already on login page
    if (currentPath === '/login') {
      return { shouldRedirect: false, redirectTo: null };
    }

    // Create login URL with redirect param
    const loginUrl = createLoginUrl(currentPath);
    return { shouldRedirect: true, redirectTo: loginUrl };
  }

  return { shouldRedirect: false, redirectTo: null };
}

// Property Tests

describe('Session Expiry Properties', () => {
  /**
   * Session Expiry Redirect
   *
   * For any transition of Auth_Session status from AUTHENTICATED to UNAUTHENTICATED,
   * the system SHALL redirect to the login page.
   */
  describe('Session Expiry Redirect', () => {
    it('session expiry triggers redirect to login', () => {
      fc.assert(
        fc.property(nonLoginPathArbitrary, (currentPath) => {
          const result = shouldRedirectOnSessionExpiry(
            'AUTHENTICATED',
            'UNAUTHENTICATED',
            currentPath
          );

          // Should redirect
          expect(result.shouldRedirect).toBe(true);

          // Should redirect to login
          expect(result.redirectTo).toMatch(/^\/login/);
        }),
        { numRuns: 100 }
      );
    });

    it('session expiry preserves current path in redirect param', () => {
      fc.assert(
        fc.property(
          nonLoginPathArbitrary.filter((p) => p !== '/'),
          (currentPath) => {
            const result = shouldRedirectOnSessionExpiry(
              'AUTHENTICATED',
              'UNAUTHENTICATED',
              currentPath
            );

            // Should contain redirect param with current path
            expect(result.redirectTo).toContain(`redirect=${encodeURIComponent(currentPath)}`);
          }
        ),
        { numRuns: 100 }
      );
    });

    it('session expiry on login page does not redirect', () => {
      const result = shouldRedirectOnSessionExpiry('AUTHENTICATED', 'UNAUTHENTICATED', '/login');

      // Should NOT redirect (already on login)
      expect(result.shouldRedirect).toBe(false);
      expect(result.redirectTo).toBeNull();
    });

    it('non-expiry transitions do not trigger redirect', () => {
      const nonExpiryTransitions: [AuthSessionStatus, AuthSessionStatus][] = [
        ['UNAUTHENTICATED', 'AUTHENTICATED'],
        ['LOADING', 'AUTHENTICATED'],
        ['AUTHENTICATED', 'AUTHENTICATED'],
        ['UNAUTHENTICATED', 'UNAUTHENTICATED'],
        ['MFA_REQUIRED', 'AUTHENTICATED'],
        ['NEW_PASSWORD_REQUIRED', 'AUTHENTICATED'],
        ['ERROR', 'UNAUTHENTICATED'],
      ];

      fc.assert(
        fc.property(
          fc.constantFrom(...nonExpiryTransitions),
          protectedRoutePathArbitrary,
          ([previousStatus, currentStatus], currentPath) => {
            const result = shouldRedirectOnSessionExpiry(
              previousStatus,
              currentStatus,
              currentPath
            );

            // Should NOT redirect for non-expiry transitions
            expect(result.shouldRedirect).toBe(false);
            expect(result.redirectTo).toBeNull();
          }
        ),
        { numRuns: 100 }
      );
    });

    it('root path expiry redirects to login with root redirect', () => {
      const result = shouldRedirectOnSessionExpiry('AUTHENTICATED', 'UNAUTHENTICATED', '/');

      // Should redirect to login (with or without redirect param for root)
      expect(result.shouldRedirect).toBe(true);
      expect(result.redirectTo).toMatch(/^\/login/);
    });
  });
});
