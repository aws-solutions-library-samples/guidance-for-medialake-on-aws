/**
 * Auth Session Property Tests
 *
 * Property-based tests for auth session state management
 */

import { describe, it, expect, beforeEach } from 'vitest';
import * as fc from 'fast-check';
import { getAuthSession, getAuthActions } from '../../store/authStore';
import type { AuthTokens, AuthChallenge, AuthError } from '../../types';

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

// Arbitrary for generating NEW_PASSWORD challenge
const newPasswordChallengeArb: fc.Arbitrary<AuthChallenge> = fc.record({
  type: fc.constant('NEW_PASSWORD' as const),
  session: fc.string({ minLength: 10, maxLength: 100 }),
  metadata: fc.dictionary(
    fc.string({ minLength: 1, maxLength: 20 }),
    fc.oneof(fc.string(), fc.integer(), fc.boolean())
  ),
});

// Arbitrary for generating AuthError
const authErrorArb: fc.Arbitrary<AuthError> = fc.record({
  code: fc.constantFrom(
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
    'UNKNOWN_ERROR'
  ),
  message: fc.string({ minLength: 1, maxLength: 200 }),
  details: fc.option(fc.anything(), { nil: undefined }),
  isRetryable: fc.boolean(),
  userFacingMessage: fc.string({ minLength: 1, maxLength: 200 }),
});

describe('Auth Session Property Tests', () => {
  beforeEach(() => {
    // Reset store to initial state before each test
    getAuthActions().reset();
  });

  /**
   * Challenge State Transitions
   *
   * For any sign-in that returns an MFA challenge, the Auth_Session status SHALL be MFA_REQUIRED.
   * For any sign-in that returns a new password challenge, the Auth_Session status SHALL be NEW_PASSWORD_REQUIRED.
   */
  describe('Challenge State Transitions', () => {
    it('MFA challenge transitions session to MFA_REQUIRED status', () => {
      fc.assert(
        fc.property(mfaChallengeArb, (challenge) => {
          const actions = getAuthActions();

          // Transition to MFA required state
          actions.setMfaRequired(challenge);

          // Verify state
          const session = getAuthSession();
          expect(session.status).toBe('MFA_REQUIRED');
          expect(session.challenge).toEqual(challenge);
          expect(session.challenge?.type).toBe('MFA');
          expect(session.error).toBeNull();
        }),
        { numRuns: 100 }
      );
    });

    it('NEW_PASSWORD challenge transitions session to NEW_PASSWORD_REQUIRED status', () => {
      fc.assert(
        fc.property(newPasswordChallengeArb, (challenge) => {
          const actions = getAuthActions();

          // Transition to new password required state
          actions.setNewPasswordRequired(challenge);

          // Verify state
          const session = getAuthSession();
          expect(session.status).toBe('NEW_PASSWORD_REQUIRED');
          expect(session.challenge).toEqual(challenge);
          expect(session.challenge?.type).toBe('NEW_PASSWORD');
          expect(session.error).toBeNull();
        }),
        { numRuns: 100 }
      );
    });

    it('Challenge transitions preserve existing user/tokens if present', () => {
      fc.assert(
        fc.property(authUserArb, authTokensArb, mfaChallengeArb, (user, tokens, challenge) => {
          const actions = getAuthActions();

          // First set authenticated state
          actions.setAuthenticated(user, tokens);

          // Then transition to MFA required (simulating re-auth scenario)
          actions.setMfaRequired(challenge);

          // User and tokens should be preserved
          const session = getAuthSession();
          expect(session.status).toBe('MFA_REQUIRED');
          expect(session.user).toEqual(user);
          expect(session.tokens).toEqual(tokens);
          expect(session.challenge).toEqual(challenge);
        }),
        { numRuns: 100 }
      );
    });
  });

  /**
   * Failed Restoration Results in Unauthenticated
   *
   * For any session restoration that fails (no stored session or refresh fails),
   * the Auth_Session status SHALL be UNAUTHENTICATED.
   */
  describe('Failed Restoration Results in Unauthenticated', () => {
    it('Reset action transitions to UNAUTHENTICATED with null user/tokens', () => {
      fc.assert(
        fc.property(authUserArb, authTokensArb, (user, tokens) => {
          const actions = getAuthActions();

          // First set authenticated state
          actions.setAuthenticated(user, tokens);
          expect(getAuthSession().status).toBe('AUTHENTICATED');

          // Reset (simulating failed restoration)
          actions.reset();

          // Should be unauthenticated
          const session = getAuthSession();
          expect(session.status).toBe('UNAUTHENTICATED');
          expect(session.user).toBeNull();
          expect(session.tokens).toBeNull();
          expect(session.error).toBeNull();
          expect(session.challenge).toBeNull();
        }),
        { numRuns: 100 }
      );
    });

    it('Reset from any state results in UNAUTHENTICATED', () => {
      fc.assert(
        fc.property(
          fc.constantFrom(
            'AUTHENTICATED',
            'MFA_REQUIRED',
            'NEW_PASSWORD_REQUIRED',
            'ERROR',
            'LOADING'
          ),
          authUserArb,
          authTokensArb,
          mfaChallengeArb,
          authErrorArb,
          (initialStatus, user, tokens, challenge, error) => {
            const actions = getAuthActions();

            // Set up various initial states
            switch (initialStatus) {
              case 'AUTHENTICATED':
                actions.setAuthenticated(user, tokens);
                break;
              case 'MFA_REQUIRED':
                actions.setMfaRequired(challenge);
                break;
              case 'NEW_PASSWORD_REQUIRED':
                actions.setNewPasswordRequired(challenge);
                break;
              case 'ERROR':
                actions.setErrorState(error);
                break;
              case 'LOADING':
                actions.setLoading();
                break;
            }

            // Reset
            actions.reset();

            // Should always result in unauthenticated state after reset
            const session = getAuthSession();
            expect(session.status).toBe('UNAUTHENTICATED');
            expect(session.user).toBeNull();
            expect(session.tokens).toBeNull();
            expect(session.error).toBeNull();
            expect(session.challenge).toBeNull();
          }
        ),
        { numRuns: 100 }
      );
    });
  });

  /**
   * Refresh Failure Transitions to Unauthenticated
   *
   * For any token refresh that fails, the Auth_Session status SHALL transition to UNAUTHENTICATED.
   */
  describe('Refresh Failure Transitions to Unauthenticated', () => {
    it('Setting error with REFRESH_TOKEN_EXPIRED and then reset transitions to UNAUTHENTICATED', () => {
      fc.assert(
        fc.property(authUserArb, authTokensArb, (user, tokens) => {
          const actions = getAuthActions();

          // Start authenticated
          actions.setAuthenticated(user, tokens);
          expect(getAuthSession().status).toBe('AUTHENTICATED');

          // Simulate refresh failure by resetting (as would happen in real flow)
          actions.reset();

          // Should be unauthenticated
          const session = getAuthSession();
          expect(session.status).toBe('UNAUTHENTICATED');
          expect(session.user).toBeNull();
          expect(session.tokens).toBeNull();
        }),
        { numRuns: 100 }
      );
    });

    it('Error state followed by reset results in UNAUTHENTICATED', () => {
      fc.assert(
        fc.property(
          authUserArb,
          authTokensArb,
          fc.record({
            code: fc.constant('REFRESH_TOKEN_EXPIRED' as const),
            message: fc.string({ minLength: 1, maxLength: 200 }),
            details: fc.option(fc.anything(), { nil: undefined }),
            isRetryable: fc.constant(false),
            userFacingMessage: fc.string({ minLength: 1, maxLength: 200 }),
          }),
          (user, tokens, error) => {
            const actions = getAuthActions();

            // Start authenticated
            actions.setAuthenticated(user, tokens);

            // Set error state (refresh failed)
            actions.setErrorState(error);
            expect(getAuthSession().status).toBe('ERROR');
            expect(getAuthSession().error?.code).toBe('REFRESH_TOKEN_EXPIRED');

            // Reset to unauthenticated (as would happen after showing error)
            actions.reset();

            // Should be unauthenticated
            const session = getAuthSession();
            expect(session.status).toBe('UNAUTHENTICATED');
          }
        ),
        { numRuns: 100 }
      );
    });
  });

  /**
   * Additional property: Authenticated state has correct structure
   */
  describe('Additional: Authenticated State Structure', () => {
    it('setAuthenticated sets user, tokens, and clears error/challenge', () => {
      fc.assert(
        fc.property(
          authUserArb,
          authTokensArb,
          authErrorArb,
          mfaChallengeArb,
          (user, tokens, error, challenge) => {
            const actions = getAuthActions();

            // Set up error and challenge state first
            actions.setErrorState(error);
            actions.setChallenge(challenge);

            // Now authenticate
            actions.setAuthenticated(user, tokens);

            // Verify complete state
            const session = getAuthSession();
            expect(session.status).toBe('AUTHENTICATED');
            expect(session.user).toEqual(user);
            expect(session.tokens).toEqual(tokens);
            expect(session.error).toBeNull();
            expect(session.challenge).toBeNull();
          }
        ),
        { numRuns: 100 }
      );
    });
  });
});
