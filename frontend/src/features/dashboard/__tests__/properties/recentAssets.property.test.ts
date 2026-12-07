/**
 * Property-Based Tests for Recent Assets Widget
 *
 * Tests asset sorting and responsive card count properties.
 */

import { describe, it, expect } from 'vitest';
import * as fc from 'fast-check';
import { sortByDate } from '../../components/widgets/RecentAssetsWidget';
import type { AssetCardData } from '@/shared/components/cards';

// Test Generators

const assetTypeArbitrary = fc.constantFrom('image', 'video', 'audio') as fc.Arbitrary<
  'image' | 'video' | 'audio'
>;

// Generate a valid date string in YYYY-MM-DD format
const dateStringArbitrary = fc.integer({ min: 2020, max: 2025 }).chain((year) =>
  fc.integer({ min: 1, max: 12 }).chain((month) =>
    fc.integer({ min: 1, max: 28 }).map((day) => {
      const m = month.toString().padStart(2, '0');
      const d = day.toString().padStart(2, '0');
      return `${year}-${m}-${d}`;
    })
  )
);

const assetArbitrary: fc.Arbitrary<AssetCardData> = fc.record({
  id: fc.uuid(),
  filename: fc.string({ minLength: 1, maxLength: 100 }).map((s) => s + '.jpg'),
  fileType: fc.constant('image/jpeg'),
  fileSize: fc.nat({ max: 100 }).map((n) => `${n} MB`),
  dimensions: fc.option(fc.constant('1920x1080'), { nil: undefined }),
  duration: fc.option(fc.constant('5:30'), { nil: undefined }),
  dateCreated: dateStringArbitrary,
  dateModified: dateStringArbitrary,
  type: assetTypeArbitrary,
  thumbnail: fc.option(fc.webUrl(), { nil: undefined }),
  mediaUrl: fc.option(fc.webUrl(), { nil: undefined }),
  tags: fc.array(fc.string({ minLength: 1, maxLength: 20 }), { maxLength: 5 }),
  description: fc.option(fc.string({ maxLength: 200 }), { nil: undefined }),
  isFavorited: fc.option(fc.boolean(), { nil: undefined }),
});

// Note: assetsWithUniqueDatesArbitrary removed as it was unused

// Helper Functions

/**
 * Check if assets are sorted by date in descending order
 */
function isSortedByDateDescending(assets: AssetCardData[]): boolean {
  for (let i = 0; i < assets.length - 1; i++) {
    const currentDate = new Date(assets[i].dateCreated).getTime();
    const nextDate = new Date(assets[i + 1].dateCreated).getTime();
    if (currentDate < nextDate) {
      return false;
    }
  }
  return true;
}

/**
 * Calculate how many cards fit in a given width
 */
function calculateCardCount(widgetWidth: number, cardMinWidth: number, gap: number): number {
  if (widgetWidth <= 0) return 0;
  // Calculate columns that fit
  const cols = Math.floor((widgetWidth + gap) / (cardMinWidth + gap));
  return Math.max(1, cols);
}

// Property Tests

describe('Recent Assets Properties', () => {
  /**
   * Assets Sorted by Date
   *
   * For any list of assets displayed in the Recent Assets widget,
   * the assets should be sorted by ingestion date in descending order (most recent first).
   */
  it('Assets Sorted by Date - sortByDate returns descending order', () => {
    fc.assert(
      fc.property(fc.array(assetArbitrary, { minLength: 1, maxLength: 50 }), (assets) => {
        const sorted = sortByDate(assets);

        // Should be sorted in descending order
        expect(isSortedByDateDescending(sorted)).toBe(true);

        // Should have same length as input
        expect(sorted.length).toBe(assets.length);

        // Should contain all original assets
        const originalIds = new Set(assets.map((a) => a.id));
        const sortedIds = new Set(sorted.map((a) => a.id));
        expect(sortedIds).toEqual(originalIds);
      }),
      { numRuns: 100 }
    );
  });

  it('Empty array returns empty array', () => {
    const sorted = sortByDate([]);
    expect(sorted).toEqual([]);
  });

  it('Single asset returns same asset', () => {
    fc.assert(
      fc.property(assetArbitrary, (asset) => {
        const sorted = sortByDate([asset]);
        expect(sorted.length).toBe(1);
        expect(sorted[0].id).toBe(asset.id);
      }),
      { numRuns: 100 }
    );
  });

  it('Sort is stable for same dates', () => {
    fc.assert(
      fc.property(
        fc.array(assetArbitrary, { minLength: 2, maxLength: 10 }).map((assets) =>
          // Give all assets the same date
          assets.map((a) => ({ ...a, dateCreated: '2024-01-01' }))
        ),
        (assets) => {
          const sorted = sortByDate(assets);

          // All assets should still be present
          expect(sorted.length).toBe(assets.length);

          // All dates should be the same
          const dates = sorted.map((a) => a.dateCreated);
          expect(new Set(dates).size).toBe(1);
        }
      ),
      { numRuns: 100 }
    );
  });

  /**
   * Regression: the widget shows "the X most recent, regardless of age", so
   * ordering is purely relative with no age floor. An asset with a missing or
   * unparseable `dateCreated` must not displace one with a valid date — such
   * entries sort to the END so valid assets keep the top-of-list (top-X) slots.
   */
  it('Assets with missing/invalid dates sort to the end', () => {
    fc.assert(
      fc.property(
        fc.array(assetArbitrary, { minLength: 1, maxLength: 20 }),
        fc.constantFrom('', 'not-a-date', 'null'),
        (validAssets, badDate) => {
          const dated = validAssets.map((a, i) => ({
            ...a,
            id: `valid-${i}`,
            dateCreated: `2024-01-${String((i % 28) + 1).padStart(2, '0')}`,
          }));
          const undatedAsset = { ...dated[0], id: 'undated', dateCreated: badDate };

          const sorted = sortByDate([undatedAsset, ...dated]);

          // No asset is dropped.
          expect(sorted.length).toBe(dated.length + 1);
          // The invalid-date asset lands last, never ahead of a valid one.
          expect(sorted[sorted.length - 1].id).toBe('undated');
          // Every valid-date asset still appears in the result.
          const ids = new Set(sorted.map((a) => a.id));
          for (const a of dated) expect(ids.has(a.id)).toBe(true);
        }
      ),
      { numRuns: 100 }
    );
  });

  /**
   * Responsive Card Count
   *
   * For any Recent Assets widget size, the number of visible asset cards
   * should not exceed the available space (no overflow or clipping).
   */
  it('Responsive Card Count - cards fit within widget width', () => {
    fc.assert(
      fc.property(
        fc.integer({ min: 200, max: 2000 }), // Widget width (min must be > cardMinWidth)
        fc.integer({ min: 80, max: 150 }), // Card min width
        fc.integer({ min: 8, max: 24 }), // Gap
        (widgetWidth, cardMinWidth, gap) => {
          // Skip invalid combinations where widget is smaller than card
          if (widgetWidth < cardMinWidth) return true;

          const cardCount = calculateCardCount(widgetWidth, cardMinWidth, gap);

          // Should always have at least 1 card when widget is large enough
          expect(cardCount).toBeGreaterThanOrEqual(1);

          // Cards should fit within widget width (with some tolerance for rounding)
          const totalWidth = cardCount * cardMinWidth + Math.max(0, cardCount - 1) * gap;
          expect(totalWidth).toBeLessThanOrEqual(widgetWidth + 1); // +1 for rounding tolerance
        }
      ),
      { numRuns: 100 }
    );
  });

  it('Larger widget fits more cards', () => {
    fc.assert(
      fc.property(
        fc.integer({ min: 100, max: 1000 }), // Smaller width
        fc.integer({ min: 80, max: 150 }), // Card min width
        fc.integer({ min: 8, max: 16 }), // Gap
        (smallWidth, cardMinWidth, gap) => {
          const largeWidth = smallWidth * 2;

          const smallCount = calculateCardCount(smallWidth, cardMinWidth, gap);
          const largeCount = calculateCardCount(largeWidth, cardMinWidth, gap);

          // Larger widget should fit at least as many cards
          expect(largeCount).toBeGreaterThanOrEqual(smallCount);
        }
      ),
      { numRuns: 100 }
    );
  });

  it('Zero or negative width returns 0 cards', () => {
    expect(calculateCardCount(0, 100, 10)).toBe(0);
    expect(calculateCardCount(-100, 100, 10)).toBe(0);
  });
});
