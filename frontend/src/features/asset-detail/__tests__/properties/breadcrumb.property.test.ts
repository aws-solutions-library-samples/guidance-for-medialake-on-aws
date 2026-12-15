/**
 * Breadcrumb Property Tests
 *
 * Breadcrumb Segment Generation
 *
 * For any navigation path, the breadcrumb component SHALL generate clickable
 * segments where each segment navigates to its corresponding route.
 */

import { describe, it, expect } from 'vitest';
import * as fc from 'fast-check';
import { generateBreadcrumbSegments } from '../../components/header/Breadcrumb';
import { COLLECTIONS_LIST_PATH } from '@/features/collections/paths';
import type { NavigationContext } from '../../types';

// Arbitrary for generating navigation context
const navigationContextArb = (): fc.Arbitrary<NavigationContext> =>
  fc.record({
    source: fc.constantFrom('search', 'collection', 'workflow', 'direct') as fc.Arbitrary<
      NavigationContext['source']
    >,
    sourceId: fc.option(fc.uuid(), { nil: undefined }),
    sourceName: fc.option(fc.string({ minLength: 1, maxLength: 50 }), { nil: undefined }),
    assetIds: fc.option(fc.array(fc.uuid(), { minLength: 0, maxLength: 10 }), { nil: undefined }),
    currentIndex: fc.option(fc.nat(9), { nil: undefined }),
  });

// Arbitrary for generating asset names
const assetNameArb = (): fc.Arbitrary<string> =>
  fc.string({ minLength: 1, maxLength: 100 }).filter((s) => s.trim().length > 0);

// Arbitrary for generating collection names
const collectionNameArb = (): fc.Arbitrary<string | undefined> =>
  fc.option(fc.string({ minLength: 1, maxLength: 50 }), { nil: undefined });

describe('Breadcrumb Property Tests', () => {
  describe('Breadcrumb Segment Generation', () => {
    it('should always include the asset name as the last segment', () => {
      fc.assert(
        fc.property(
          fc.option(navigationContextArb(), { nil: null }),
          assetNameArb(),
          collectionNameArb(),
          (context, assetName, collectionName) => {
            const segments = generateBreadcrumbSegments(context, assetName, collectionName);

            // Last segment should be the asset name
            expect(segments.length).toBeGreaterThan(0);
            expect(segments[segments.length - 1].label).toBe(assetName);
          }
        ),
        { numRuns: 100 }
      );
    });

    it('should generate at least 2 segments (root + asset)', () => {
      fc.assert(
        fc.property(
          fc.option(navigationContextArb(), { nil: null }),
          assetNameArb(),
          collectionNameArb(),
          (context, assetName, collectionName) => {
            const segments = generateBreadcrumbSegments(context, assetName, collectionName);

            // Should have at least root and asset
            expect(segments.length).toBeGreaterThanOrEqual(2);
          }
        ),
        { numRuns: 100 }
      );
    });

    it('should include correct root segment based on source', () => {
      fc.assert(
        fc.property(navigationContextArb(), assetNameArb(), (context, assetName) => {
          const segments = generateBreadcrumbSegments(context, assetName);

          const expectedRoots: Record<NavigationContext['source'], string> = {
            search: 'Search Results',
            collection: 'Collections',
            workflow: 'Workflows',
            direct: 'Assets',
          };

          expect(segments[0].label).toBe(expectedRoots[context.source]);
        }),
        { numRuns: 100 }
      );
    });

    it('should include collection name when source is collection', () => {
      fc.assert(
        fc.property(
          fc.uuid(),
          fc.string({ minLength: 1, maxLength: 50 }),
          assetNameArb(),
          (sourceId, sourceName, assetName) => {
            const context: NavigationContext = {
              source: 'collection',
              sourceId,
              sourceName,
            };

            const segments = generateBreadcrumbSegments(context, assetName);

            // Should have Collections -> Collection Name -> Asset
            expect(segments.length).toBe(3);
            expect(segments[0].label).toBe('Collections');
            expect(segments[1].label).toBe(sourceName);
            expect(segments[2].label).toBe(assetName);
          }
        ),
        { numRuns: 100 }
      );
    });

    it('should include workflow name when source is workflow', () => {
      fc.assert(
        fc.property(
          fc.uuid(),
          fc.string({ minLength: 1, maxLength: 50 }),
          assetNameArb(),
          (sourceId, sourceName, assetName) => {
            const context: NavigationContext = {
              source: 'workflow',
              sourceId,
              sourceName,
            };

            const segments = generateBreadcrumbSegments(context, assetName);

            // Should have Workflows -> Workflow Name -> Asset
            expect(segments.length).toBe(3);
            expect(segments[0].label).toBe('Workflows');
            expect(segments[1].label).toBe(sourceName);
            expect(segments[2].label).toBe(assetName);
          }
        ),
        { numRuns: 100 }
      );
    });

    it('should have href for root segment and last segment should not have href', () => {
      fc.assert(
        fc.property(
          fc.option(navigationContextArb(), { nil: null }),
          assetNameArb(),
          collectionNameArb(),
          (context, assetName, collectionName) => {
            const segments = generateBreadcrumbSegments(context, assetName, collectionName);

            // First segment (root) should always have href
            expect(segments[0].href).toBeDefined();

            // Last segment should not have href (current page)
            expect(segments[segments.length - 1].href).toBeUndefined();
          }
        ),
        { numRuns: 100 }
      );
    });

    it('should generate correct href for collection source', () => {
      fc.assert(
        fc.property(fc.uuid(), assetNameArb(), (sourceId, assetName) => {
          const context: NavigationContext = {
            source: 'collection',
            sourceId,
            sourceName: 'Test Collection',
          };

          const segments = generateBreadcrumbSegments(context, assetName);

          expect(segments[0].href).toBe(COLLECTIONS_LIST_PATH);
          expect(segments[1].href).toBe(`/collections/${sourceId}`);
        }),
        { numRuns: 100 }
      );
    });

    it('should generate correct href for workflow source', () => {
      fc.assert(
        fc.property(fc.uuid(), assetNameArb(), (sourceId, assetName) => {
          const context: NavigationContext = {
            source: 'workflow',
            sourceId,
            sourceName: 'Test Workflow',
          };

          const segments = generateBreadcrumbSegments(context, assetName);

          expect(segments[0].href).toBe('/workflows');
          expect(segments[1].href).toBe(`/workflows/${sourceId}`);
        }),
        { numRuns: 100 }
      );
    });

    it('should default to Assets root when context is null', () => {
      fc.assert(
        fc.property(assetNameArb(), (assetName) => {
          const segments = generateBreadcrumbSegments(null, assetName);

          expect(segments[0].label).toBe('Assets');
          expect(segments[0].href).toBe('/assets');
        }),
        { numRuns: 100 }
      );
    });

    it('should use collectionName fallback when sourceName is not provided', () => {
      fc.assert(
        fc.property(
          fc.uuid(),
          fc.string({ minLength: 1, maxLength: 50 }),
          assetNameArb(),
          (sourceId, collectionName, assetName) => {
            const context: NavigationContext = {
              source: 'collection',
              sourceId,
              // No sourceName
            };

            const segments = generateBreadcrumbSegments(context, assetName, collectionName);

            // Should use collectionName as fallback
            expect(segments[1].label).toBe(collectionName);
          }
        ),
        { numRuns: 100 }
      );
    });
  });
});
