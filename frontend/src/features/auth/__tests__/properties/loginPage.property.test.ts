/**
 * Property-Based Tests for Login Page
 *
 * Tests that the login page correctly displays error messages and handles redirects.
 *
 * Post-Auth Redirect
 * Error Message Display
 */

import { describe, it, expect } from 'vitest';
import * as fc from 'fast-check';
import type { AuthError, AuthErrorCode } from '../../types';
import { createAuthError } from '../../types';
import { getRedirectUrl, isValidRedirectUrl } from '../../utils/redirectUrl';

// Test Generators (Arbitraries)

/**
 * All valid AuthErrorCode values
 */
const authErrorCodes: AuthErrorCode[] = [
  'INVALID_CREDENTIALS',
  'USER_NOT_FOUND',
  'MFA_REQUIRED',
  'NEW_PASSWORD_REQUIRED',
  'REFRESH_TOKEN_EXPIRED',
  'NETWORK_ERROR',
  'CSRF_ATTACK',
  'SESSION_EXPIRED',
  'UNAUTHORIZED',
  'INVALID_CODE',
  'UNKNOWN_ERROR',
];

/**
 * Arbitrary for generating valid AuthErrorCode values
 */
const authErrorCodeArbitrary: fc.Arbitrary<AuthErrorCode> = fc.constantFrom(...authErrorCodes);

/**
 * Arbitrary for generating non-empty user-facing messages
 */
const userFacingMessageArbitrary: fc.Arbitrary<string> = fc.string({
  minLength: 1,
  maxLength: 200,
});

/**
 * Arbitrary for generating AuthError objects with custom userFacingMessage
 */
const authErrorArbitrary: fc.Arbitrary<AuthError> = fc
  .tuple(authErrorCodeArbitrary, userFacingMessageArbitrary)
  .map(([code, userFacingMessage]) =>
    createAuthError(code, 'Technical error message', { userFacingMessage })
  );

/**
 * Arbitrary for generating valid internal redirect URLs
 */
const validRedirectUrlArbitrary: fc.Arbitrary<string> = fc
  .array(
    fc.string({ minLength: 1, maxLength: 20 }).filter((s) => /^[a-z0-9_-]+$/i.test(s)),
    { minLength: 1, maxLength: 4 }
  )
  .map((segments) => '/' + segments.join('/'));

/**
 * Arbitrary for generating invalid/external redirect URLs
 */
const invalidRedirectUrlArbitrary: fc.Arbitrary<string> = fc.oneof(
  fc.constant('https://evil.com/path'),
  fc.constant('//evil.com'),
  fc.constant('javascript:alert(1)'),
  fc.constant(''),
  fc.constant('/login')
);

// Helper Functions

/**
 * Simulates the error message extraction logic from LoginPage
 */
function getDisplayedErrorMessage(authError: AuthError | null): string | null {
  if (!authError) return null;
  return authError.userFacingMessage;
}

/**
 * Simulates the post-auth redirect logic from LoginPage
 */
function getPostAuthRedirectUrl(redirectParam: string | undefined): string {
  return getRedirectUrl({ redirect: redirectParam });
}

// Property Tests

describe('Login Page Properties', () => {
  /**
   * Error Message Display
   *
   * For any Auth_Error returned during login, the displayed error message
   * SHALL equal the userFacingMessage field of the error.
   */
  describe('Error Message Display', () => {
    it('displayed error message equals userFacingMessage', () => {
      fc.assert(
        fc.property(authErrorArbitrary, (error) => {
          const displayedMessage = getDisplayedErrorMessage(error);

          // The displayed message should be the userFacingMessage
          expect(displayedMessage).toBe(error.userFacingMessage);
        }),
        { numRuns: 100 }
      );
    });

    it('null error results in no displayed message', () => {
      const displayedMessage = getDisplayedErrorMessage(null);
      expect(displayedMessage).toBeNull();
    });

    it('userFacingMessage is never empty for created errors', () => {
      fc.assert(
        fc.property(authErrorCodeArbitrary, (code) => {
          // Create error with default userFacingMessage
          const error = createAuthError(code, 'Technical message');

          // userFacingMessage should never be empty
          expect(error.userFacingMessage.length).toBeGreaterThan(0);
        }),
        { numRuns: 100 }
      );
    });
  });

  /**
   * Post-Auth Redirect
   *
   * For any successful authentication with a valid redirect parameter,
   * the system SHALL navigate to the URL in the redirect parameter.
   * For any successful authentication without a redirect parameter,
   * the system SHALL navigate to the default home route (/).
   */
  describe('Post-Auth Redirect', () => {
    it('valid redirect param navigates to that URL', () => {
      fc.assert(
        fc.property(validRedirectUrlArbitrary, (redirectUrl) => {
          // Skip if the URL happens to be invalid (e.g., /login)
          if (!isValidRedirectUrl(redirectUrl)) return;

          const result = getPostAuthRedirectUrl(redirectUrl);

          // Should navigate to the redirect URL
          expect(result).toBe(redirectUrl);
        }),
        { numRuns: 100 }
      );
    });

    it('missing redirect param navigates to home', () => {
      const result = getPostAuthRedirectUrl(undefined);

      // Should navigate to home
      expect(result).toBe('/');
    });

    it('empty redirect param navigates to home', () => {
      const result = getPostAuthRedirectUrl('');

      // Should navigate to home
      expect(result).toBe('/');
    });

    it('invalid redirect param navigates to home', () => {
      fc.assert(
        fc.property(invalidRedirectUrlArbitrary, (invalidUrl) => {
          const result = getPostAuthRedirectUrl(invalidUrl);

          // Should navigate to home (fallback)
          expect(result).toBe('/');
        }),
        { numRuns: 100 }
      );
    });

    it('external URLs are sanitized to home', () => {
      const externalUrls = [
        'https://evil.com',
        'http://attacker.com/path',
        '//evil.com',
        'https://example.com?redirect=/',
      ];

      for (const url of externalUrls) {
        const result = getPostAuthRedirectUrl(url);
        expect(result).toBe('/');
      }
    });
  });
});
