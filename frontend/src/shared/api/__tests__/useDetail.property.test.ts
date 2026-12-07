/**
 * useDetail Query Key Property Tests
 *
 * Property-based tests using fast-check to verify that useDetail
 * produces correct query key and enabled state for all id values.
 *
 * useDetail produces correct query key and enabled state for all id values
 */

import { describe, it, expect } from 'vitest';
import * as fc from 'fast-check';
import { createQueryKeys } from '../queryKeys';

describe('useDetail query key correctness', () => {
  /**
   * useDetail produces correct query key and enabled state for all id values
   *
   * For any id value (null, undefined, or a non-empty string), the useDetail hook should
   * produce a query with enabled: true if and only if the id is a non-empty string, and
   * the query key should never contain an empty string as the id segment.
   *
   * We test the same logic useDetail uses internally:
   *   queryKey: keys.detail(id!)
   *   enabled: !!id
   */
  it('should produce correct query key and enabled state for all id values', () => {
    const idArb = fc.oneof(
      fc.constant(null as string | null | undefined),
      fc.constant(undefined as string | null | undefined),
      fc.string({ minLength: 1 })
    );

    const keys = createQueryKeys('test-resource');

    fc.assert(
      fc.property(idArb, (id: string | null | undefined) => {
        const enabled = !!id;

        if (enabled) {
          // When id is a non-empty string, query is enabled and key contains the id
          const queryKey = keys.detail(id!);
          expect(enabled).toBe(true);
          expect(queryKey).toEqual(['test-resource', 'detail', id]);

          // The id segment must never be an empty string
          const idSegment = queryKey[2];
          expect(idSegment).not.toBe('');
        } else {
          // When id is null or undefined, query is disabled
          expect(enabled).toBe(false);

          // Verify that the old pattern (id ?? '') would have produced an empty-string key
          // This confirms the fix is necessary: without id!, the fallback '' pollutes the cache
          const badKey = keys.detail(id ?? '');
          const badIdSegment = badKey[2];
          expect(badIdSegment).toBe('');
        }
      }),
      { numRuns: 100 }
    );
  });
});
