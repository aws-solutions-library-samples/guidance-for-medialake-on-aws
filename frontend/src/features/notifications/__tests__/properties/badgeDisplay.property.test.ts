/**
 * Badge Display Property Tests
 *
 * Property-based tests for notification badge display logic.
 *
 */

import { describe, it, expect } from 'vitest';
import * as fc from 'fast-check';
import { formatBadgeCount } from '../../components/NotificationBell';

describe('Badge Display Properties', () => {
  /**
   * Unread Badge Display
   *
   * For any unread count N, the badge display SHALL show the exact count if N ≤ 9,
   * otherwise SHALL show "9+".
   */
  it('displays exact count for counts 1-9, "9+" for counts above 9', () => {
    fc.assert(
      fc.property(fc.integer({ min: 1, max: 1000 }), (count) => {
        const display = formatBadgeCount(count);

        if (count <= 9) {
          expect(display).toBe(String(count));
        } else {
          expect(display).toBe('9+');
        }
      }),
      { numRuns: 100 }
    );
  });

  /**
   * Property: Zero count returns empty string
   *
   * For a count of 0, the badge display SHALL return an empty string.
   */
  it('returns empty string for zero count', () => {
    fc.assert(
      fc.property(fc.constant(0), (count) => {
        const display = formatBadgeCount(count);
        expect(display).toBe('');
      }),
      { numRuns: 100 }
    );
  });

  /**
   * Property: Negative counts return empty string
   *
   * For any negative count, the badge display SHALL return an empty string.
   */
  it('returns empty string for negative counts', () => {
    fc.assert(
      fc.property(fc.integer({ min: -1000, max: -1 }), (count) => {
        const display = formatBadgeCount(count);
        expect(display).toBe('');
      }),
      { numRuns: 100 }
    );
  });

  /**
   * Property: Boundary at 9
   *
   * The count of 9 SHALL display "9", and the count of 10 SHALL display "9+".
   */
  it('correctly handles boundary at 9', () => {
    fc.assert(
      fc.property(fc.constantFrom(9, 10), (count) => {
        const display = formatBadgeCount(count);

        if (count === 9) {
          expect(display).toBe('9');
        } else {
          expect(display).toBe('9+');
        }
      }),
      { numRuns: 100 }
    );
  });

  /**
   * Property: Display is deterministic
   *
   * For any count, calling formatBadgeCount multiple times SHALL return the same result.
   */
  it('badge display is deterministic', () => {
    fc.assert(
      fc.property(fc.integer({ min: -100, max: 1000 }), (count) => {
        const display1 = formatBadgeCount(count);
        const display2 = formatBadgeCount(count);
        const display3 = formatBadgeCount(count);

        expect(display1).toBe(display2);
        expect(display2).toBe(display3);
      }),
      { numRuns: 100 }
    );
  });

  /**
   * Property: Large counts always show "9+"
   *
   * For any count greater than 9, the display SHALL always be "9+".
   */
  it('large counts always display "9+"', () => {
    fc.assert(
      fc.property(fc.integer({ min: 10, max: 1000000 }), (count) => {
        const display = formatBadgeCount(count);
        expect(display).toBe('9+');
      }),
      { numRuns: 100 }
    );
  });

  /**
   * Property: Small positive counts show exact number
   *
   * For any count from 1 to 9, the display SHALL be the exact number as a string.
   */
  it('small positive counts show exact number', () => {
    fc.assert(
      fc.property(fc.integer({ min: 1, max: 9 }), (count) => {
        const display = formatBadgeCount(count);
        expect(display).toBe(String(count));
        expect(parseInt(display, 10)).toBe(count);
      }),
      { numRuns: 100 }
    );
  });
});
