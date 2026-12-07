/**
 * Property-Based Tests for AuthError Structure
 *
 * Tests that AuthError objects conform to the required structure
 * with all mandatory fields populated.
 *
 * AuthError Structure Validation
 */

import { describe, it, expect } from 'vitest';
import * as fc from 'fast-check';
import type { AuthErrorCode, AuthError } from '../../types';
import { createAuthError, isAuthError } from '../../types';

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
 * Arbitrary for generating non-empty strings (for messages)
 */
const nonEmptyStringArbitrary: fc.Arbitrary<string> = fc.string({ minLength: 1, maxLength: 200 });

/**
 * Arbitrary for generating optional error details
 */
const errorDetailsArbitrary: fc.Arbitrary<unknown> = fc.option(fc.jsonValue(), { nil: undefined });

/**
 * Arbitrary for generating complete AuthError objects via createAuthError
 */
const authErrorArbitrary: fc.Arbitrary<AuthError> = fc
  .tuple(
    authErrorCodeArbitrary,
    nonEmptyStringArbitrary,
    errorDetailsArbitrary,
    fc.boolean(),
    fc.option(nonEmptyStringArbitrary, { nil: undefined })
  )
  .map(([code, message, details, isRetryable, userFacingMessage]) =>
    createAuthError(code, message, {
      details,
      isRetryable,
      userFacingMessage,
    })
  );

/**
 * Arbitrary for generating AuthError objects with default options
 */
const authErrorWithDefaultsArbitrary: fc.Arbitrary<AuthError> = fc
  .tuple(authErrorCodeArbitrary, nonEmptyStringArbitrary)
  .map(([code, message]) => createAuthError(code, message));

// Property Tests

describe('AuthError Structure Properties', () => {
  /**
   * AuthError Structure Validation
   *
   * For any error returned by Auth_Provider, the AuthError SHALL contain
   * non-null code, message, isRetryable, and userFacingMessage fields.
   */
  it('AuthError Structure Validation - all required fields are non-null', () => {
    fc.assert(
      fc.property(authErrorArbitrary, (error) => {
        // code must be a non-null string matching AuthErrorCode
        expect(error.code).not.toBeNull();
        expect(typeof error.code).toBe('string');
        expect(authErrorCodes).toContain(error.code);

        // message must be a non-null string
        expect(error.message).not.toBeNull();
        expect(typeof error.message).toBe('string');

        // isRetryable must be a non-null boolean
        expect(error.isRetryable).not.toBeNull();
        expect(typeof error.isRetryable).toBe('boolean');

        // userFacingMessage must be a non-null string
        expect(error.userFacingMessage).not.toBeNull();
        expect(typeof error.userFacingMessage).toBe('string');
      }),
      { numRuns: 100 }
    );
  });

  /**
   * Tests that createAuthError with default options produces valid AuthError
   */
  it('createAuthError with defaults produces valid AuthError structure', () => {
    fc.assert(
      fc.property(authErrorWithDefaultsArbitrary, (error) => {
        // All required fields should be present and non-null
        expect(error.code).not.toBeNull();
        expect(error.message).not.toBeNull();
        expect(error.isRetryable).not.toBeNull();
        expect(error.userFacingMessage).not.toBeNull();

        // isRetryable should have correct default based on code
        const retryableCodes: AuthErrorCode[] = ['NETWORK_ERROR', 'UNAUTHORIZED'];
        expect(error.isRetryable).toBe(retryableCodes.includes(error.code));

        // userFacingMessage should be a non-empty string
        expect(error.userFacingMessage.length).toBeGreaterThan(0);
      }),
      { numRuns: 100 }
    );
  });

  /**
   * Tests that isAuthError type guard correctly identifies AuthError objects
   */
  it('isAuthError type guard correctly identifies valid AuthError objects', () => {
    fc.assert(
      fc.property(authErrorArbitrary, (error) => {
        // Valid AuthError should pass the type guard
        expect(isAuthError(error)).toBe(true);
      }),
      { numRuns: 100 }
    );
  });

  /**
   * Tests that isAuthError type guard rejects invalid objects
   */
  it('isAuthError type guard rejects invalid objects', () => {
    fc.assert(
      fc.property(
        fc.oneof(
          fc.constant(null),
          fc.constant(undefined),
          fc.string(),
          fc.integer(),
          fc.boolean(),
          fc.array(fc.anything()),
          // Objects missing required fields
          fc.record({
            code: fc.string(),
            // missing message, isRetryable, userFacingMessage
          }),
          fc.record({
            code: fc.string(),
            message: fc.string(),
            // missing isRetryable, userFacingMessage
          }),
          fc.record({
            code: fc.string(),
            message: fc.string(),
            isRetryable: fc.string(), // wrong type
            userFacingMessage: fc.string(),
          })
        ),
        (invalidValue) => {
          expect(isAuthError(invalidValue)).toBe(false);
        }
      ),
      { numRuns: 100 }
    );
  });

  /**
   * Tests that each error code has a meaningful default user-facing message
   */
  it('each AuthErrorCode has a non-empty default userFacingMessage', () => {
    fc.assert(
      fc.property(authErrorCodeArbitrary, (code) => {
        const error = createAuthError(code, 'Test message');

        // userFacingMessage should be non-empty
        expect(error.userFacingMessage.length).toBeGreaterThan(0);

        // userFacingMessage should not be the technical message
        // (unless explicitly set)
        expect(error.userFacingMessage).not.toBe('Test message');
      }),
      { numRuns: 100 }
    );
  });

  /**
   * Tests that custom userFacingMessage overrides the default
   */
  it('custom userFacingMessage overrides default', () => {
    fc.assert(
      fc.property(authErrorCodeArbitrary, nonEmptyStringArbitrary, (code, customMessage) => {
        const error = createAuthError(code, 'Technical message', {
          userFacingMessage: customMessage,
        });

        expect(error.userFacingMessage).toBe(customMessage);
      }),
      { numRuns: 100 }
    );
  });

  /**
   * Tests that custom isRetryable overrides the default
   */
  it('custom isRetryable overrides default', () => {
    fc.assert(
      fc.property(authErrorCodeArbitrary, fc.boolean(), (code, customRetryable) => {
        const error = createAuthError(code, 'Technical message', {
          isRetryable: customRetryable,
        });

        expect(error.isRetryable).toBe(customRetryable);
      }),
      { numRuns: 100 }
    );
  });

  /**
   * Tests that details field is properly preserved
   */
  it('details field is properly preserved', () => {
    fc.assert(
      fc.property(authErrorCodeArbitrary, fc.jsonValue(), (code, details) => {
        const error = createAuthError(code, 'Technical message', { details });

        expect(error.details).toEqual(details);
      }),
      { numRuns: 100 }
    );
  });
});
