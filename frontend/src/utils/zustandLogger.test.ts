/**
 * Zustand Logger Middleware Tests
 *
 * Property-based tests for state change logging.
 */

import { describe, it, expect } from 'vitest';
import * as fc from 'fast-check';
import { truncateState } from './zustandLogger';

const MAX_STATE_LENGTH = 200;

describe('Zustand Logger Middleware', () => {
  /**
   * State Change Truncation
   *
   * For any Zustand state change log, the serialized state representation
   * SHALL NOT exceed 200 characters.
   */
  describe('State Change Truncation', () => {
    it('should truncate state to max length', () => {
      fc.assert(
        fc.property(
          fc.dictionary(
            fc.string({ minLength: 1, maxLength: 20 }),
            fc.oneof(
              fc.string(),
              fc.integer(),
              fc.boolean(),
              fc.array(fc.string(), { maxLength: 10 })
            ),
            { minKeys: 0, maxKeys: 50 }
          ),
          (state) => {
            const result = truncateState(state, MAX_STATE_LENGTH);

            // Result should not exceed max length + truncation indicator
            const maxWithIndicator = MAX_STATE_LENGTH + '...[truncated]'.length;
            expect(result.length).toBeLessThanOrEqual(maxWithIndicator);
          }
        ),
        { numRuns: 100 }
      );
    });

    it('should preserve short states exactly', () => {
      fc.assert(
        fc.property(
          fc.dictionary(fc.string({ minLength: 1, maxLength: 5 }), fc.string({ maxLength: 10 }), {
            minKeys: 0,
            maxKeys: 3,
          }),
          (state) => {
            const json = JSON.stringify(state);

            // Only test states that are short enough
            if (json.length <= MAX_STATE_LENGTH) {
              const result = truncateState(state, MAX_STATE_LENGTH);
              expect(result).toBe(json);
            }
          }
        ),
        { numRuns: 100 }
      );
    });

    it('should add truncation indicator for long states', () => {
      fc.assert(
        fc.property(fc.string({ minLength: 300, maxLength: 500 }), (longValue) => {
          const state = { data: longValue };
          const result = truncateState(state, MAX_STATE_LENGTH);

          // Should be truncated
          expect(result).toContain('...[truncated]');

          // Should start with valid JSON
          expect(result.startsWith('{')).toBe(true);
        }),
        { numRuns: 100 }
      );
    });
  });

  describe('Unit Tests', () => {
    it('should handle empty objects', () => {
      expect(truncateState({})).toBe('{}');
    });

    it('should handle null', () => {
      expect(truncateState(null)).toBe('null');
    });

    it('should handle arrays', () => {
      expect(truncateState([1, 2, 3])).toBe('[1,2,3]');
    });

    it('should handle circular references gracefully', () => {
      const circular: Record<string, unknown> = { a: 1 };
      circular.self = circular;

      const result = truncateState(circular);
      expect(result).toBe('[unserializable]');
    });

    it('should handle undefined', () => {
      const result = truncateState(undefined);
      // JSON.stringify(undefined) returns undefined, not a string
      expect(result).toBe('[unserializable]');
    });

    it('should truncate at exact boundary', () => {
      const exactLength = 'a'.repeat(MAX_STATE_LENGTH - 2); // Account for quotes
      const result = truncateState(exactLength, MAX_STATE_LENGTH);

      // Should not be truncated since it fits exactly
      expect(result).toBe(JSON.stringify(exactLength));
    });
  });
});
