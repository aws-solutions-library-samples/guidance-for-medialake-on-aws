/**
 * Asset Detail Search Schema Property Tests
 *
 * Property-based tests using fast-check to verify the search schema
 * validates and transforms all valid parameter combinations correctly.
 *
 * Search schema validates and transforms all valid parameter combinations
 */

import { describe, it, expect } from 'vitest';
import * as fc from 'fast-check';
import { assetDetailSearchSchema } from '@/routes/_layout/assets/$assetId';

describe('assetDetailSearchSchema Property Tests', () => {
  /**
   * Search schema validates and transforms all valid parameter combinations
   *
   * For any object with a valid source enum value (or missing), arbitrary optional strings
   * for sourceId and sourceName, a comma-separated string for assetIds, and a numeric string
   * for currentIndex, parsing through the schema should succeed and produce correct types.
   */
  it('should validate and transform all valid parameter combinations', () => {
    const sourceArb = fc.constantFrom('search', 'collection', 'workflow', 'direct');
    const optionalSource = fc.option(sourceArb, { nil: undefined });
    const optionalString = fc.option(fc.string({ minLength: 1, maxLength: 50 }), {
      nil: undefined,
    });
    const optionalAssetIds = fc.option(
      fc
        .array(
          fc.string({ minLength: 1, maxLength: 20 }).filter((s) => !s.includes(',')),
          {
            minLength: 1,
            maxLength: 5,
          }
        )
        .map((arr) => arr.join(',')),
      { nil: undefined }
    );
    const optionalIndex = fc.option(fc.integer({ min: 0, max: 10000 }), { nil: undefined });

    fc.assert(
      fc.property(
        optionalSource,
        optionalString,
        optionalString,
        optionalAssetIds,
        optionalIndex,
        (source, sourceId, sourceName, assetIdsStr, currentIndex) => {
          const input: Record<string, unknown> = {};
          if (source !== undefined) input.source = source;
          if (sourceId !== undefined) input.sourceId = sourceId;
          if (sourceName !== undefined) input.sourceName = sourceName;
          if (assetIdsStr !== undefined) input.assetIds = assetIdsStr;
          if (currentIndex !== undefined) input.currentIndex = String(currentIndex);
          // The Files-deck deep link is independent of the navigation context, so
          // parsing must never couple the two.

          const result = assetDetailSearchSchema.parse(input);

          // source should pass through unchanged
          if (source !== undefined) {
            expect(result.source).toBe(source);
          } else {
            expect(result.source).toBeUndefined();
          }

          // sourceId and sourceName pass through as strings
          if (sourceId !== undefined) {
            expect(result.sourceId).toBe(sourceId);
          }
          if (sourceName !== undefined) {
            expect(result.sourceName).toBe(sourceName);
          }

          // assetIds should be transformed from comma-separated string to array
          if (assetIdsStr !== undefined) {
            expect(Array.isArray(result.assetIds)).toBe(true);
            expect(result.assetIds).toEqual(assetIdsStr.split(','));
          } else {
            expect(result.assetIds).toBeUndefined();
          }

          // currentIndex should be coerced to a number
          if (currentIndex !== undefined) {
            expect(typeof result.currentIndex).toBe('number');
            expect(result.currentIndex).toBe(currentIndex);
          } else {
            expect(result.currentIndex).toBeUndefined();
          }
        }
      ),
      { numRuns: 100 }
    );
  });

  /**
   * The Files-deck deep link (`?rep=&comp=&v=`) — the URL contract that lets a
   * link say "look at THIS representation" rather than just "this asset".
   *
   * Each part is independently optional, and a partial link must still parse:
   * `?rep=` alone is the common case (highlight a representation), while
   * `?comp=` or `?v=` refine it.
   */
  it('parses the Files-deck deep link with any subset of its parts', () => {
    const optionalId = fc.option(fc.string({ minLength: 1, maxLength: 30 }), { nil: undefined });
    // `v` is an opaque representation version id.
    const optionalVersion = fc.option(fc.string({ minLength: 1, maxLength: 30 }), {
      nil: undefined,
    });

    fc.assert(
      fc.property(optionalId, optionalId, optionalVersion, (rep, comp, v) => {
        const input: Record<string, unknown> = {};
        if (rep !== undefined) input.rep = rep;
        if (comp !== undefined) input.comp = comp;
        // Arrives from a URL, so always a string on the wire.
        if (v !== undefined) input.v = v;

        const result = assetDetailSearchSchema.parse(input);

        expect(result.rep).toBe(rep);
        expect(result.comp).toBe(comp);
        expect(result.v).toBe(v);
      }),
      { numRuns: 100 }
    );
  });

  it('accepts canonical tab ids and treats unknown tab ids as missing', () => {
    expect(
      assetDetailSearchSchema.parse({ leftTab: 'pipelines', rightTab: 'comments-reviews' })
    ).toMatchObject({ leftTab: 'pipelines', rightTab: 'comments-reviews' });

    expect(assetDetailSearchSchema.parse({ leftTab: 'unknown' }).leftTab).toBeUndefined();
    expect(assetDetailSearchSchema.parse({ rightTab: 'transcript' }).rightTab).toBeUndefined();
  });

  it('round-trips validated asset id arrays while preserving every deep-link field', () => {
    const result = assetDetailSearchSchema.parse({
      source: 'collection',
      sourceId: 'collection-1',
      sourceName: 'Review queue',
      assetIds: ['asset-1', 'asset-2'],
      currentIndex: 1,
      leftTab: 'embedded',
      rightTab: 'entities',
      rep: 'rep-1',
      comp: 'component-1',
      v: '01JD3V7Q8ZK0N2XG5A6B4C9D1E',
      t: 12.5,
      te: 18.25,
    });

    expect(result).toEqual({
      source: 'collection',
      sourceId: 'collection-1',
      sourceName: 'Review queue',
      assetIds: ['asset-1', 'asset-2'],
      currentIndex: 1,
      leftTab: 'embedded',
      rightTab: 'entities',
      rep: 'rep-1',
      comp: 'component-1',
      v: '01JD3V7Q8ZK0N2XG5A6B4C9D1E',
      t: 12.5,
      te: 18.25,
    });
  });
});
