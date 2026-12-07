/**
 * Login Cache Clearing Property Tests
 *
 * Property-based tests for cache clearing behavior during login.
 *
 * Login Clears Previous Cache
 */

import { describe, it, expect, beforeEach } from 'vitest';
import * as fc from 'fast-check';
import { getAuthSession, getAuthActions } from '../../store/authStore';
import {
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

describe('Login Cache Clearing Property Tests', () => {
  beforeEach(() => {
    // Reset store to initial state before each test
    getAuthActions().reset();
  });

  /**
   * Login Clears Previous Cache
   *
   * For any successful login, the TanStack Query cache SHALL NOT contain
   * data from previous sessions.
   */
  describe('Login Clears Previous Cache', () => {
    it('invalidateAndClearCache removes all cached data before login', async () => {
      await fc.assert(
        fc.asyncProperty(
          fc.array(fc.tuple(queryKeyArb, queryDataArb), { minLength: 1, maxLength: 10 }),
          async (previousSessionData) => {
            const queryClient = createQueryClient();

            // Simulate previous session data in cache
            for (const [key, data] of previousSessionData) {
              queryClient.setQueryData(key, data);
            }

            // Verify cache has previous session data
            expect(getCacheSize(queryClient)).toBeGreaterThan(0);

            // Clear cache before login (as done in signIn)
            await invalidateAndClearCache(queryClient);

            // Verify cache is empty (no previous session data)
            expect(getCacheSize(queryClient)).toBe(0);

            // Verify all previous query keys return undefined
            for (const [key] of previousSessionData) {
              expect(queryClient.getQueryData(key)).toBeUndefined();
            }
          }
        ),
        { numRuns: 100 }
      );
    });

    it('Login flow clears cache and then allows new session data', async () => {
      await fc.assert(
        fc.asyncProperty(
          authUserArb,
          authTokensArb,
          fc.array(fc.tuple(queryKeyArb, queryDataArb), { minLength: 1, maxLength: 5 }),
          fc.array(fc.tuple(queryKeyArb, queryDataArb), { minLength: 1, maxLength: 5 }),
          async (user, tokens, previousSessionData, newSessionData) => {
            const actions = getAuthActions();
            const queryClient = createQueryClient();

            // Simulate previous session
            actions.setAuthenticated(
              { ...user, id: 'previous-user' },
              { ...tokens, accessToken: 'previous-token' }
            );
            for (const [key, data] of previousSessionData) {
              queryClient.setQueryData(key, data);
            }

            // Verify previous session state
            expect(getAuthSession().status).toBe('AUTHENTICATED');
            expect(getCacheSize(queryClient)).toBeGreaterThan(0);

            // Simulate login flow: clear cache first
            await invalidateAndClearCache(queryClient);

            // Verify cache is cleared
            expect(getCacheSize(queryClient)).toBe(0);

            // Complete login with new user
            actions.setAuthenticated(user, tokens);

            // Add new session data
            for (const [key, data] of newSessionData) {
              queryClient.setQueryData(key, data);
            }

            // Verify new session state
            expect(getAuthSession().status).toBe('AUTHENTICATED');
            expect(getAuthSession().user).toEqual(user);

            // Verify previous session data is not accessible
            for (const [key] of previousSessionData) {
              // Previous data should be gone unless the same key was used in new session
              const newDataForKey = newSessionData.find(
                ([newKey]) => JSON.stringify(newKey) === JSON.stringify(key)
              );
              if (!newDataForKey) {
                expect(queryClient.getQueryData(key)).toBeUndefined();
              }
            }
          }
        ),
        { numRuns: 100 }
      );
    });

    it('Cache clearing is idempotent - multiple clears have same effect', async () => {
      await fc.assert(
        fc.asyncProperty(
          fc.array(fc.tuple(queryKeyArb, queryDataArb), { minLength: 1, maxLength: 5 }),
          fc.integer({ min: 1, max: 5 }),
          async (queriesData, clearCount) => {
            const queryClient = createQueryClient();

            // Populate cache
            for (const [key, data] of queriesData) {
              queryClient.setQueryData(key, data);
            }

            // Clear multiple times
            for (let i = 0; i < clearCount; i++) {
              await invalidateAndClearCache(queryClient);
            }

            // Cache should still be empty
            expect(getCacheSize(queryClient)).toBe(0);
          }
        ),
        { numRuns: 100 }
      );
    });

    it('Empty cache before login remains empty after clear', async () => {
      await fc.assert(
        fc.asyncProperty(fc.constant(null), async () => {
          const queryClient = createQueryClient();

          // Verify cache starts empty
          expect(getCacheSize(queryClient)).toBe(0);

          // Clear empty cache
          await invalidateAndClearCache(queryClient);

          // Cache should still be empty
          expect(getCacheSize(queryClient)).toBe(0);
        }),
        { numRuns: 100 }
      );
    });
  });
});
