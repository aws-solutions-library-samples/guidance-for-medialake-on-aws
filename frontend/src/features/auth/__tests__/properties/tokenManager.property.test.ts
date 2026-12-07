/**
 * TokenManager Property Tests
 *
 * Property-based tests for TokenManager functionality
 */

import { describe, it, expect, beforeEach, vi, afterEach } from 'vitest';
import * as fc from 'fast-check';
import { TokenManager } from '../../token-manager/TokenManager';
import { encrypt, decrypt, isEncrypted } from '../../token-manager/encryption';
import type { AuthTokens } from '../../types';

// Arbitrary for generating valid AuthTokens
const authTokensArb = fc
  .record({
    accessToken: fc.string({ minLength: 10, maxLength: 100 }),
    idToken: fc.option(fc.string({ minLength: 10, maxLength: 100 }), { nil: undefined }),
    refreshToken: fc.option(fc.string({ minLength: 10, maxLength: 100 }), { nil: undefined }),
    expiresIn: fc.integer({ min: 60, max: 86400 }), // 1 minute to 24 hours
    tokenType: fc.constant('Bearer' as const),
    issuedAt: fc.integer({ min: 1000000000, max: 2000000000 }), // Valid unix timestamps
  })
  .map((record): AuthTokens => ({
    ...record,
    idToken: record.idToken,
    refreshToken: record.refreshToken,
  }));

// Arbitrary for refresh threshold (1 to 600 seconds)
const refreshThresholdArb = fc.integer({ min: 1, max: 600 });

describe('TokenManager Property Tests', () => {
  beforeEach(() => {
    vi.useFakeTimers();
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  /**
   * Near-expiry Triggers Refresh
   *
   * For any access token within the refresh threshold of expiry,
   * isExpiredOrNearExpiry() SHALL return true.
   */
  it('tokens within refresh threshold are detected as near-expiry', () => {
    fc.assert(
      fc.property(
        authTokensArb,
        refreshThresholdArb,
        fc.integer({ min: 0, max: 599 }), // Time offset within threshold
        (tokens, threshold, offsetWithinThreshold) => {
          // Ensure offset is within the threshold
          const actualOffset = Math.min(offsetWithinThreshold, threshold - 1);

          const manager = new TokenManager({
            storage: 'memory',
            refreshThresholdSeconds: threshold,
          });

          // Set tokens
          manager.setTokens(tokens);

          // Set current time to be within threshold of expiry
          const expiresAt = tokens.issuedAt + tokens.expiresIn;
          const timeWithinThreshold = (expiresAt - actualOffset) * 1000;
          vi.setSystemTime(timeWithinThreshold);

          // Should detect as near-expiry
          expect(manager.isExpiredOrNearExpiry()).toBe(true);
        }
      ),
      { numRuns: 100 }
    );
  });

  /**
   * Additional property: tokens NOT within threshold should NOT be detected as near-expiry
   */
  it('tokens outside refresh threshold are not detected as near-expiry', () => {
    fc.assert(
      fc.property(
        authTokensArb,
        refreshThresholdArb,
        fc.integer({ min: 1, max: 1000 }), // Extra time beyond threshold
        (tokens, threshold, extraTime) => {
          const manager = new TokenManager({
            storage: 'memory',
            refreshThresholdSeconds: threshold,
          });

          manager.setTokens(tokens);

          // Set current time to be well before threshold
          const expiresAt = tokens.issuedAt + tokens.expiresIn;
          const timeBeforeThreshold = (expiresAt - threshold - extraTime) * 1000;
          vi.setSystemTime(timeBeforeThreshold);

          // Should NOT detect as near-expiry
          expect(manager.isExpiredOrNearExpiry()).toBe(false);
        }
      ),
      { numRuns: 100 }
    );
  });

  /**
   * Concurrent Refresh Coordination
   *
   * For any N concurrent calls to coordinateRefresh, exactly one refresh operation
   * SHALL be executed, and all N calls SHALL receive the same result.
   */
  it('concurrent refresh calls execute only once and return same result', async () => {
    await fc.assert(
      fc.asyncProperty(
        authTokensArb,
        fc.integer({ min: 2, max: 10 }), // Number of concurrent calls
        async (tokens, concurrentCalls) => {
          vi.useRealTimers(); // Need real timers for async

          const manager = new TokenManager({
            storage: 'memory',
          });

          let refreshCallCount = 0;

          // Create a refresh function that tracks calls
          const refreshFn = async (): Promise<AuthTokens> => {
            refreshCallCount++;
            // Simulate async operation
            await new Promise((resolve) => setTimeout(resolve, 10));
            return tokens;
          };

          // Make N concurrent calls
          const promises = Array.from({ length: concurrentCalls }, () =>
            manager.coordinateRefresh(refreshFn)
          );

          // Wait for all to complete
          const results = await Promise.all(promises);

          // Exactly one refresh should have been executed
          expect(refreshCallCount).toBe(1);

          // All results should be the same tokens
          for (const result of results) {
            expect(result).toEqual(tokens);
          }

          vi.useFakeTimers(); // Restore fake timers
        }
      ),
      { numRuns: 100 }
    );
  });

  /**
   * Token Encryption in localStorage
   *
   * For any tokens stored in localStorage, the stored value SHALL NOT be valid JSON
   * (indicating encryption), and decryption with the correct key SHALL produce
   * the original tokens.
   */
  it('encrypted tokens are not valid JSON and decrypt correctly', () => {
    fc.assert(
      fc.property(
        authTokensArb,
        fc.string({ minLength: 8, maxLength: 64 }), // Encryption key
        (tokens, encryptionKey) => {
          // Serialize tokens to JSON
          const jsonData = JSON.stringify(tokens);

          // Encrypt the data
          const encrypted = encrypt(jsonData, encryptionKey);

          // Encrypted data should NOT be valid JSON
          expect(isEncrypted(encrypted)).toBe(true);

          // Decryption with correct key should produce original data
          const decrypted = decrypt(encrypted, encryptionKey);
          expect(decrypted).toBe(jsonData);

          // Parsed decrypted data should equal original tokens
          const parsed = JSON.parse(decrypted) as AuthTokens;
          expect(parsed).toEqual(tokens);
        }
      ),
      { numRuns: 100 }
    );
  });

  /**
   * Token Serialization Round-trip
   *
   * For any valid AuthTokens object, serializing then deserializing SHALL produce
   * an equivalent object where all fields match the original.
   */
  it('token serialization round-trip produces equivalent object', () => {
    fc.assert(
      fc.property(authTokensArb, (tokens) => {
        // Create manager and set tokens
        const originalManager = new TokenManager({
          storage: 'memory',
        });
        originalManager.setTokens(tokens);

        // Serialize
        const serialized = originalManager.serialize();

        // Deserialize into new manager
        const restoredManager = TokenManager.deserialize(serialized, {
          storage: 'memory',
        });

        // Get tokens from restored manager
        const restoredTokens = restoredManager.getTokens();

        // Should be equivalent
        expect(restoredTokens).toEqual(tokens);
      }),
      { numRuns: 100 }
    );
  });

  /**
   * null tokens serialize and deserialize correctly
   */
  it('null tokens serialize and deserialize correctly', () => {
    const manager = new TokenManager({ storage: 'memory' });

    // No tokens set
    const serialized = manager.serialize();
    expect(serialized).toBe('null');

    // Deserialize null
    const restored = TokenManager.deserialize(serialized, { storage: 'memory' });
    expect(restored.getTokens()).toBeNull();
  });

  /**
   * OAuth State Storage and Expiration
   *
   * For any generated OAuth state parameter, the Token_Manager SHALL store it with
   * a TTL of 10 minutes, and the state SHALL NOT be retrievable after expiration.
   */
  it('OAuth state expires after TTL', () => {
    fc.assert(
      fc.property(
        fc.integer({ min: 100, max: 10000 }), // TTL in ms
        (ttlMs) => {
          const manager = new TokenManager({ storage: 'memory' });

          // Generate and store state
          const state = manager.generateState();
          manager.storeState(state, ttlMs);

          // Before expiration - should be valid
          vi.setSystemTime(Date.now() + ttlMs - 1);
          // Note: We can't validate without consuming, so we test expiration

          // After expiration - should be invalid
          vi.setSystemTime(Date.now() + ttlMs + 1);
          expect(manager.validateState(state)).toBe(false);
        }
      ),
      { numRuns: 100 }
    );
  });

  /**
   * state is valid before expiration
   */
  it('OAuth state is valid before expiration', () => {
    fc.assert(
      fc.property(
        fc.integer({ min: 1000, max: 600000 }), // TTL in ms (1s to 10min)
        fc.integer({ min: 0, max: 999 }), // Time offset before expiration
        (ttlMs, offsetBeforeExpiry) => {
          const manager = new TokenManager({ storage: 'memory' });
          const startTime = Date.now();
          vi.setSystemTime(startTime);

          // Generate and store state
          const state = manager.generateState();
          manager.storeState(state, ttlMs);

          // Set time to before expiration
          const timeBeforeExpiry = startTime + ttlMs - offsetBeforeExpiry - 1;
          vi.setSystemTime(timeBeforeExpiry);

          // Should be valid
          expect(manager.validateState(state)).toBe(true);
        }
      ),
      { numRuns: 100 }
    );
  });

  /**
   * OAuth State Validation Round-trip
   *
   * For any OAuth state parameter that is generated and stored, validating with
   * the same state value SHALL return true AND the state SHALL be invalidated
   * (removed) after successful validation.
   */
  it('OAuth state validation consumes the state (one-time use)', () => {
    fc.assert(
      fc.property(fc.integer({ min: 1, max: 100 }), (numStates) => {
        const manager = new TokenManager({ storage: 'memory' });

        // Generate and store multiple states
        const states: string[] = [];
        for (let i = 0; i < numStates; i++) {
          const state = manager.generateState();
          manager.storeState(state);
          states.push(state);
        }

        // Each state should validate exactly once
        for (const state of states) {
          // First validation should succeed
          expect(manager.validateState(state)).toBe(true);

          // Second validation should fail (state consumed)
          expect(manager.validateState(state)).toBe(false);
        }
      }),
      { numRuns: 100 }
    );
  });

  /**
   * generated states are unique
   */
  it('generated states are unique', () => {
    fc.assert(
      fc.property(fc.integer({ min: 2, max: 100 }), (numStates) => {
        const manager = new TokenManager({ storage: 'memory' });

        const states = new Set<string>();
        for (let i = 0; i < numStates; i++) {
          const state = manager.generateState();
          states.add(state);
        }

        // All states should be unique
        expect(states.size).toBe(numStates);
      }),
      { numRuns: 100 }
    );
  });
});
