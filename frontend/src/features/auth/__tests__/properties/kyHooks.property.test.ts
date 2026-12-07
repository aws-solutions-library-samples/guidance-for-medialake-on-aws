/**
 * Ky Hooks Property Tests
 *
 * Property-based tests for authenticated Ky HTTP client hooks
 */

import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import * as fc from 'fast-check';
import type { NormalizedOptions } from 'ky';
import { createTokenInjectionHook, createUnauthorizedHandler } from '../../api/authKy';
import { TokenManager } from '../../token-manager/TokenManager';
import type { AuthTokens } from '../../types';

// Arbitrary for generating valid access tokens
// Tokens must not have leading/trailing whitespace as HTTP headers normalize whitespace
const accessTokenArb = fc
  .string({ minLength: 10, maxLength: 200 })
  .filter((s) => s.trim().length > 0 && s === s.trim());

// Arbitrary for generating valid AuthTokens
const authTokensArb = fc
  .record({
    accessToken: accessTokenArb,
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

// Arbitrary for generating valid URLs
const urlArb = fc.webUrl();

describe('Ky Hooks Property Tests', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  /**
   * Ky Injects Token
   *
   * For any authenticated request made through the Ky instance,
   * the request headers SHALL contain Authorization: Bearer {accessToken}.
   */
  describe('Ky Injects Token', () => {
    it('injects Bearer token into request headers when token is available', async () => {
      await fc.assert(
        fc.asyncProperty(accessTokenArb, urlArb, async (token, url) => {
          // Create a mock getAccessToken function
          const getAccessToken = vi.fn().mockResolvedValue(token);

          // Create the hook
          const hook = createTokenInjectionHook(getAccessToken);

          // Create a mock request
          const request = new Request(url);

          // Execute the hook with state parameter
          await hook(request, {} as NormalizedOptions, { retryCount: 0 });

          // Verify the Authorization header was set correctly
          expect(request.headers.get('Authorization')).toBe(`Bearer ${token}`);
          expect(getAccessToken).toHaveBeenCalledTimes(1);
        }),
        { numRuns: 100 }
      );
    });

    it('does not inject token when getAccessToken returns null', async () => {
      await fc.assert(
        fc.asyncProperty(urlArb, async (url) => {
          // Create a mock getAccessToken that returns null
          const getAccessToken = vi.fn().mockResolvedValue(null);

          // Create the hook
          const hook = createTokenInjectionHook(getAccessToken);

          // Create a mock request
          const request = new Request(url);

          // Execute the hook with state parameter
          await hook(request, {} as NormalizedOptions, { retryCount: 0 });

          // Verify no Authorization header was set
          expect(request.headers.get('Authorization')).toBeNull();
          expect(getAccessToken).toHaveBeenCalledTimes(1);
        }),
        { numRuns: 100 }
      );
    });
  });

  /**
   * 401 Triggers Refresh and Retry
   *
   * For any API request that returns 401, the Ky afterResponse hook SHALL attempt
   * token refresh AND retry the original request with the new token using ky.retry().
   */
  describe('401 Triggers Refresh and Retry', () => {
    it('attempts token refresh when receiving 401 response', async () => {
      await fc.assert(
        fc.asyncProperty(authTokensArb, urlArb, async (newTokens, url) => {
          const tokenManager = new TokenManager({ storage: 'memory' });
          const refreshTokens = vi.fn().mockResolvedValue(newTokens.accessToken);
          const onRefreshFailure = vi.fn();

          const hook = createUnauthorizedHandler({
            refreshTokens,
            onRefreshFailure,
            tokenManager,
          });

          // Create a mock 401 response
          const request = new Request(url);
          const response = new Response(null, { status: 401 });

          // Execute the hook (first attempt, retryCount = 0)
          const result = await hook(request, {} as NormalizedOptions, response, { retryCount: 0 });

          // Verify refresh was attempted
          expect(refreshTokens).toHaveBeenCalledTimes(1);

          // Verify onRefreshFailure was NOT called (refresh succeeded)
          expect(onRefreshFailure).not.toHaveBeenCalled();

          // Result should be a retry signal (ky.retry returns a special object)
          // The actual retry mechanism is handled by Ky internally
          expect(result).toBeDefined();
        }),
        { numRuns: 100 }
      );
    });

    it('does not attempt refresh on non-401 responses', async () => {
      await fc.assert(
        fc.asyncProperty(
          fc.integer({ min: 200, max: 599 }).filter((status) => status !== 401),
          urlArb,
          async (status, url) => {
            const tokenManager = new TokenManager({ storage: 'memory' });
            const refreshTokens = vi.fn();
            const onRefreshFailure = vi.fn();

            const hook = createUnauthorizedHandler({
              refreshTokens,
              onRefreshFailure,
              tokenManager,
            });

            const request = new Request(url);
            const response = new Response(null, { status });

            const result = await hook(request, {} as NormalizedOptions, response, {
              retryCount: 0,
            });

            // Verify refresh was NOT attempted
            expect(refreshTokens).not.toHaveBeenCalled();
            expect(onRefreshFailure).not.toHaveBeenCalled();

            // Should return the original response
            expect(result).toBe(response);
          }
        ),
        { numRuns: 100 }
      );
    });

    it('does not retry on subsequent 401 responses (prevents infinite loop)', async () => {
      await fc.assert(
        fc.asyncProperty(
          urlArb,
          fc.integer({ min: 1, max: 5 }), // retryCount > 0
          async (url, retryCount) => {
            const tokenManager = new TokenManager({ storage: 'memory' });
            const refreshTokens = vi.fn();
            const onRefreshFailure = vi.fn();

            const hook = createUnauthorizedHandler({
              refreshTokens,
              onRefreshFailure,
              tokenManager,
            });

            const request = new Request(url);
            const response = new Response(null, { status: 401 });

            // Execute with retryCount > 0 (already retried)
            const result = await hook(request, {} as NormalizedOptions, response, { retryCount });

            // Verify refresh was NOT attempted (to prevent infinite loop)
            expect(refreshTokens).not.toHaveBeenCalled();
            expect(onRefreshFailure).not.toHaveBeenCalled();

            // Should return the original 401 response
            expect(result).toBe(response);
          }
        ),
        { numRuns: 100 }
      );
    });
  });

  /**
   * Refresh Failure Triggers Sign-out
   *
   * For any 401 response where token refresh fails, the Auth_Provider signOut
   * SHALL be called.
   */
  describe('Refresh Failure Triggers Sign-out', () => {
    it('triggers sign-out when token refresh fails', async () => {
      await fc.assert(
        fc.asyncProperty(urlArb, fc.string(), async (url, errorMessage) => {
          const tokenManager = new TokenManager({ storage: 'memory' });
          const refreshTokens = vi.fn().mockRejectedValue(new Error(errorMessage));
          const onRefreshFailure = vi.fn();

          const hook = createUnauthorizedHandler({
            refreshTokens,
            onRefreshFailure,
            tokenManager,
          });

          const request = new Request(url);
          const response = new Response(null, { status: 401 });

          // Execute the hook
          const result = await hook(request, {} as NormalizedOptions, response, { retryCount: 0 });

          // Verify refresh was attempted
          expect(refreshTokens).toHaveBeenCalledTimes(1);

          // Verify onRefreshFailure was called
          expect(onRefreshFailure).toHaveBeenCalledTimes(1);

          // Should return the original 401 response
          expect(result).toBe(response);
        }),
        { numRuns: 100 }
      );
    });
  });
});
