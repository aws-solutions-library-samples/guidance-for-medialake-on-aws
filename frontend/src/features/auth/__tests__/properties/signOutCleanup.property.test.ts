/**
 * Sign-out Cleanup Property Tests
 *
 * Property-based tests for sign-out cleanup behavior including
 * token clearing, session reset, and query cache invalidation.
 *
 * Sign-out Cleanup
 */

import { describe, it, expect, beforeEach } from 'vitest';
import * as fc from 'fast-check';
import { getAuthSession, getAuthActions } from '../../store/authStore';
import { TokenManager } from '../../token-manager/TokenManager';
import {
  clearQueryCache,
  invalidateAndClearCache,
  getCacheSize,
  createQueryClient,
} from '../../../../lib/queryClient';
import type { AuthTokens, AuthUser } from '../../types';

// Arbitrary for generating valid AuthUser
const authUserArb: fc.Arbitrary<AuthUser> = fc.record({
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
const authTokensArb: fc.Arbitrary<AuthTokens> = fc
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

// Arbitrary for generating query keys
const queryKeyArb = fc.array(fc.string({ minLength: 1, maxLength: 20 }), {
  minLength: 1,
  maxLength: 3,
});

// Arbitrary for generating query data
const queryDataArb = fc.oneof(
  fc.string(),
  fc.integer(),
  fc.array(fc.string()),
  fc.dictionary(fc.string(), fc.string())
);

describe('Sign-out Cleanup Property Tests', () => {
  beforeEach(() => {
    // Reset store to initial state before each test
    getAuthActions().reset();
  });

  /**
   * Sign-out Cleanup
   *
   * For any sign-out operation:
   * - The Token_Manager SHALL have null tokens
   * - The Auth_Session status SHALL be UNAUTHENTICATED
   * - The Query_Client cache SHALL be empty
   */
  describe('Sign-out Cleanup', () => {
    it('clearQueryCache empties the query cache', () => {
      fc.assert(
        fc.property(
          fc.array(fc.tuple(queryKeyArb, queryDataArb), { minLength: 1, maxLength: 10 }),
          (queriesData) => {
            // Create a fresh query client for this test
            const queryClient = createQueryClient();

            // Populate the cache with queries
            for (const [key, data] of queriesData) {
              queryClient.setQueryData(key, data);
            }

            // Verify cache has data
            expect(getCacheSize(queryClient)).toBeGreaterThan(0);

            // Clear the cache
            clearQueryCache(queryClient);

            // Verify cache is empty
            expect(getCacheSize(queryClient)).toBe(0);
          }
        ),
        { numRuns: 100 }
      );
    });

    it('Auth store reset clears user and tokens', () => {
      fc.assert(
        fc.property(authUserArb, authTokensArb, (user, tokens) => {
          const actions = getAuthActions();

          // Set authenticated state
          actions.setAuthenticated(user, tokens);

          // Verify authenticated
          let session = getAuthSession();
          expect(session.status).toBe('AUTHENTICATED');
          expect(session.user).toEqual(user);
          expect(session.tokens).toEqual(tokens);

          // Reset (simulating sign-out)
          actions.reset();

          // Verify unauthenticated
          session = getAuthSession();
          expect(session.status).toBe('UNAUTHENTICATED');
          expect(session.user).toBeNull();
          expect(session.tokens).toBeNull();
          expect(session.error).toBeNull();
          expect(session.challenge).toBeNull();
        }),
        { numRuns: 100 }
      );
    });

    it('TokenManager clear removes all tokens', () => {
      fc.assert(
        fc.property(authTokensArb, (tokens) => {
          const tokenManager = new TokenManager({ storage: 'memory' });

          // Set tokens
          tokenManager.setTokens(tokens);

          // Verify tokens are set
          expect(tokenManager.getTokens()).toEqual(tokens);
          expect(tokenManager.getAccessToken()).toBe(tokens.accessToken);

          // Clear tokens
          tokenManager.clear();

          // Verify tokens are cleared
          expect(tokenManager.getTokens()).toBeNull();
          expect(tokenManager.getAccessToken()).toBeNull();
        }),
        { numRuns: 100 }
      );
    });

    it('Complete sign-out cleanup: store reset + cache clear + token clear', () => {
      fc.assert(
        fc.property(
          authUserArb,
          authTokensArb,
          fc.array(fc.tuple(queryKeyArb, queryDataArb), { minLength: 1, maxLength: 5 }),
          (user, tokens, queriesData) => {
            // Setup
            const actions = getAuthActions();
            const tokenManager = new TokenManager({ storage: 'memory' });
            const queryClient = createQueryClient();

            // Set authenticated state
            actions.setAuthenticated(user, tokens);
            tokenManager.setTokens(tokens);

            // Populate query cache
            for (const [key, data] of queriesData) {
              queryClient.setQueryData(key, data);
            }

            // Verify initial state
            expect(getAuthSession().status).toBe('AUTHENTICATED');
            expect(tokenManager.getTokens()).not.toBeNull();
            expect(getCacheSize(queryClient)).toBeGreaterThan(0);

            // Perform sign-out cleanup
            actions.reset();
            tokenManager.clear();
            clearQueryCache(queryClient);

            // Verify complete cleanup
            const session = getAuthSession();
            expect(session.status).toBe('UNAUTHENTICATED');
            expect(session.user).toBeNull();
            expect(session.tokens).toBeNull();
            expect(tokenManager.getTokens()).toBeNull();
            expect(getCacheSize(queryClient)).toBe(0);
          }
        ),
        { numRuns: 100 }
      );
    });

    it('invalidateAndClearCache cancels queries and clears cache', async () => {
      await fc.assert(
        fc.asyncProperty(
          fc.array(fc.tuple(queryKeyArb, queryDataArb), { minLength: 1, maxLength: 5 }),
          async (queriesData) => {
            const queryClient = createQueryClient();

            // Populate the cache
            for (const [key, data] of queriesData) {
              queryClient.setQueryData(key, data);
            }

            // Verify cache has data
            expect(getCacheSize(queryClient)).toBeGreaterThan(0);

            // Invalidate and clear
            await invalidateAndClearCache(queryClient);

            // Verify cache is empty
            expect(getCacheSize(queryClient)).toBe(0);
          }
        ),
        { numRuns: 100 }
      );
    });
  });
});
