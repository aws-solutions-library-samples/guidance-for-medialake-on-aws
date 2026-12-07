/**
 * WebSocket Reconnection Property Tests
 *
 * Property-based tests for WebSocket reconnection logic.
 *
 */

import { describe, it, expect } from 'vitest';
import * as fc from 'fast-check';
import { calculateReconnectDelay } from '../../hooks/useWebSocketNotifications';

// Constants matching the implementation
const RECONNECT_BASE_DELAY = 1000;
const RECONNECT_MAX_DELAY = 30_000;

describe('WebSocket Reconnection Properties', () => {
  /**
   * Reconnection Backoff
   *
   * For any connection failure, the reconnection delay SHALL be
   * min(baseDelay × 2^attempt, maxDelay) where baseDelay=1000ms and maxDelay=30000ms.
   */
  it('calculates reconnection delay with exponential backoff formula', () => {
    fc.assert(
      fc.property(fc.integer({ min: 0, max: 20 }), (attempt) => {
        const delay = calculateReconnectDelay(attempt);
        const expectedDelay = Math.min(
          RECONNECT_BASE_DELAY * Math.pow(2, attempt),
          RECONNECT_MAX_DELAY
        );

        expect(delay).toBe(expectedDelay);
      }),
      { numRuns: 100 }
    );
  });

  /**
   * Property: First attempt uses base delay
   *
   * For the first reconnection attempt (attempt=0), the delay SHALL be the base delay.
   */
  it('first attempt uses base delay of 1000ms', () => {
    fc.assert(
      fc.property(fc.constant(0), (attempt) => {
        const delay = calculateReconnectDelay(attempt);
        expect(delay).toBe(RECONNECT_BASE_DELAY);
      }),
      { numRuns: 100 }
    );
  });

  /**
   * Property: Delay never exceeds max
   *
   * For any attempt number, the delay SHALL never exceed the maximum delay.
   */
  it('delay never exceeds maximum of 30000ms', () => {
    fc.assert(
      fc.property(fc.integer({ min: 0, max: 100 }), (attempt) => {
        const delay = calculateReconnectDelay(attempt);
        expect(delay).toBeLessThanOrEqual(RECONNECT_MAX_DELAY);
      }),
      { numRuns: 100 }
    );
  });

  /**
   * Property: Delay is always positive
   *
   * For any attempt number, the delay SHALL always be a positive number.
   */
  it('delay is always positive', () => {
    fc.assert(
      fc.property(fc.integer({ min: 0, max: 100 }), (attempt) => {
        const delay = calculateReconnectDelay(attempt);
        expect(delay).toBeGreaterThan(0);
      }),
      { numRuns: 100 }
    );
  });

  /**
   * Property: Delay increases with attempts
   *
   * For consecutive attempts before reaching max, the delay SHALL increase.
   */
  it('delay increases with consecutive attempts until max is reached', () => {
    fc.assert(
      fc.property(fc.integer({ min: 0, max: 10 }), (attempt) => {
        const delay1 = calculateReconnectDelay(attempt);
        const delay2 = calculateReconnectDelay(attempt + 1);

        // Either delay2 is greater, or both have reached max
        expect(delay2).toBeGreaterThanOrEqual(delay1);
      }),
      { numRuns: 100 }
    );
  });

  /**
   * Property: Delay doubles each attempt
   *
   * For attempts before reaching max, the delay SHALL double with each attempt.
   */
  it('delay doubles with each attempt before reaching max', () => {
    fc.assert(
      fc.property(fc.integer({ min: 0, max: 4 }), (attempt) => {
        const delay1 = calculateReconnectDelay(attempt);
        const delay2 = calculateReconnectDelay(attempt + 1);

        // If delay1 hasn't reached max, delay2 should be double
        if (delay1 < RECONNECT_MAX_DELAY) {
          const expectedDouble = Math.min(delay1 * 2, RECONNECT_MAX_DELAY);
          expect(delay2).toBe(expectedDouble);
        }
      }),
      { numRuns: 100 }
    );
  });

  /**
   * Property: Delay calculation is deterministic
   *
   * For any attempt number, calling calculateReconnectDelay multiple times
   * SHALL return the same delay.
   */
  it('delay calculation is deterministic', () => {
    fc.assert(
      fc.property(fc.integer({ min: 0, max: 50 }), (attempt) => {
        const delay1 = calculateReconnectDelay(attempt);
        const delay2 = calculateReconnectDelay(attempt);
        const delay3 = calculateReconnectDelay(attempt);

        expect(delay1).toBe(delay2);
        expect(delay2).toBe(delay3);
      }),
      { numRuns: 100 }
    );
  });

  /**
   * Property: Known delay values
   *
   * Specific attempt numbers SHALL produce known delay values.
   */
  it('produces known delay values for specific attempts', () => {
    const knownValues = [
      { attempt: 0, expected: 1000 },
      { attempt: 1, expected: 2000 },
      { attempt: 2, expected: 4000 },
      { attempt: 3, expected: 8000 },
      { attempt: 4, expected: 16000 },
      { attempt: 5, expected: 30000 }, // Capped at max
      { attempt: 10, expected: 30000 }, // Still capped
    ];

    fc.assert(
      fc.property(fc.constantFrom(...knownValues), ({ attempt, expected }) => {
        const delay = calculateReconnectDelay(attempt);
        expect(delay).toBe(expected);
      }),
      { numRuns: 100 }
    );
  });
});
