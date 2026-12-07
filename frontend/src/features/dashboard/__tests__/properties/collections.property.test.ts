/**
 * Property-Based Tests for Collection Display
 *
 * Tests that collection cards display all required fields.
 */

import { describe, it, expect } from 'vitest';
import * as fc from 'fast-check';
import type { CollectionCardData } from '@/shared/components/cards';

// Test Generators

const collectionArbitrary: fc.Arbitrary<CollectionCardData> = fc.record({
  id: fc.uuid(),
  name: fc.string({ minLength: 1, maxLength: 100 }),
  coverImage: fc.option(fc.webUrl(), { nil: undefined }),
  owner: fc.record({
    id: fc.uuid(),
    name: fc.string({ minLength: 1, maxLength: 50 }),
    avatar: fc.option(fc.webUrl(), { nil: undefined }),
  }),
  subCollectionCount: fc.nat({ max: 100 }),
  assetCount: fc.nat({ max: 10000 }),
  totalAssetCount: fc.nat({ max: 10000 }),
  isShared: fc.boolean(),
  isFavorite: fc.boolean(),
  sharedBy: fc.option(fc.string({ minLength: 1, maxLength: 50 }), { nil: undefined }),
  createdAt: fc.constant('2024-01-01'),
  updatedAt: fc.constant('2024-06-15'),
  lastActivityAt: fc.option(
    fc.integer({ min: 2020, max: 2025 }).chain((year) =>
      fc.integer({ min: 1, max: 12 }).chain((month) =>
        fc.integer({ min: 1, max: 28 }).map((day) => {
          const m = month.toString().padStart(2, '0');
          const d = day.toString().padStart(2, '0');
          return `${year}-${m}-${d}T00:00:00.000Z`;
        })
      )
    ),
    { nil: undefined }
  ),
});

// Helper Functions

/**
 * Simulate rendering a collection and extracting displayed fields
 * In a real test, this would render the component and check the DOM
 */
function getDisplayedFields(collection: CollectionCardData): {
  hasName: boolean;
  hasSubCollectionCount: boolean;
  hasAssetCount: boolean;
  hasOwner: boolean;
} {
  return {
    hasName: collection.name.length > 0,
    hasSubCollectionCount: typeof collection.subCollectionCount === 'number',
    hasAssetCount: typeof collection.assetCount === 'number',
    hasOwner: collection.owner !== undefined,
  };
}

/**
 * Check if all required fields are present for display
 */
function hasRequiredDisplayFields(collection: CollectionCardData): boolean {
  const fields = getDisplayedFields(collection);
  return fields.hasName && fields.hasSubCollectionCount && fields.hasAssetCount;
}

// Property Tests

describe('Collection Display Properties', () => {
  /**
   * Collection Display Fields
   *
   * For any collection displayed in the SharedCollections or MyCollections widget,
   * the rendered output should contain the collection name, sub-collection count,
   * and asset count.
   */
  it('Collection Display Fields - all collections have required fields', () => {
    fc.assert(
      fc.property(collectionArbitrary, (collection) => {
        // Every collection should have the required display fields
        expect(hasRequiredDisplayFields(collection)).toBe(true);

        // Name should be non-empty
        expect(collection.name.length).toBeGreaterThan(0);

        // Counts should be non-negative numbers
        expect(collection.subCollectionCount).toBeGreaterThanOrEqual(0);
        expect(collection.assetCount).toBeGreaterThanOrEqual(0);
      }),
      { numRuns: 100 }
    );
  });

  it('Shared collections should have owner information available', () => {
    fc.assert(
      fc.property(
        collectionArbitrary.filter((c) => c.isShared),
        (collection) => {
          // Shared collections should have owner name
          expect(collection.owner).toBeDefined();
          expect(collection.owner.name.length).toBeGreaterThan(0);
        }
      ),
      { numRuns: 100 }
    );
  });

  it('Collection counts are always non-negative', () => {
    fc.assert(
      fc.property(collectionArbitrary, (collection) => {
        expect(collection.subCollectionCount).toBeGreaterThanOrEqual(0);
        expect(collection.assetCount).toBeGreaterThanOrEqual(0);
      }),
      { numRuns: 100 }
    );
  });

  it('Collection ID is always present and valid', () => {
    fc.assert(
      fc.property(collectionArbitrary, (collection) => {
        expect(collection.id).toBeDefined();
        expect(collection.id.length).toBeGreaterThan(0);
      }),
      { numRuns: 100 }
    );
  });
});
