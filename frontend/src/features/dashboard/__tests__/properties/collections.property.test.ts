/**
 * Property-Based Tests for Collection Display
 *
 * Tests that the card data the widgets render is complete for any collection the API can
 * return: the summary mapper must carry the name and both counts, and the counts must never
 * be negative.
 */

import { describe, it, expect } from 'vitest';
import * as fc from 'fast-check';
import { makeCollection } from '@/features/collections/__tests__/fixtures';
import { toCollectionCardData } from '@/features/collections/mappers';
import type { Collection } from '@/features/collections/types';

// Test Generators

const collectionArbitrary: fc.Arbitrary<Collection> = fc
  .record({
    id: fc.uuid(),
    name: fc.string({ minLength: 1, maxLength: 100 }),
    ownerId: fc.uuid(),
    subCollectionCount: fc.nat({ max: 100 }),
    itemCount: fc.nat({ max: 10000 }),
    shareCount: fc.nat({ max: 20 }),
  })
  .map(({ id, name, ownerId, subCollectionCount, itemCount, shareCount }) =>
    makeCollection({
      id,
      name,
      owner: { kind: 'user', id: ownerId },
      shareCount,
      counts: {
        itemCount,
        subCollectionCount,
        subtreeItemCount: itemCount,
        subtreeCollectionCount: subCollectionCount,
        asOf: null,
      },
    })
  );

// Property Tests

describe('Collection Display Properties', () => {
  it('Collection Display Fields - the card data carries the name and both counts', () => {
    fc.assert(
      fc.property(collectionArbitrary, (collection) => {
        const card = toCollectionCardData(collection);
        expect(card.name).toBe(collection.name);
        expect(card.name.length).toBeGreaterThan(0);
        expect(card.subCollectionCount).toBe(collection.counts.subCollectionCount);
        expect(card.itemCount).toBe(collection.counts.itemCount);
      }),
      { numRuns: 100 }
    );
  });

  it('A collection is shared exactly when it has grants', () => {
    fc.assert(
      fc.property(collectionArbitrary, (collection) => {
        expect(toCollectionCardData(collection).isShared).toBe(collection.shareCount > 0);
      }),
      { numRuns: 100 }
    );
  });

  it('Collection counts are always non-negative', () => {
    fc.assert(
      fc.property(collectionArbitrary, (collection) => {
        const card = toCollectionCardData(collection);
        expect(card.subCollectionCount).toBeGreaterThanOrEqual(0);
        expect(card.itemCount).toBeGreaterThanOrEqual(0);
      }),
      { numRuns: 100 }
    );
  });

  it('Collection ID is always present and valid', () => {
    fc.assert(
      fc.property(collectionArbitrary, (collection) => {
        const card = toCollectionCardData(collection);
        expect(card.id.length).toBeGreaterThan(0);
      }),
      { numRuns: 100 }
    );
  });
});
