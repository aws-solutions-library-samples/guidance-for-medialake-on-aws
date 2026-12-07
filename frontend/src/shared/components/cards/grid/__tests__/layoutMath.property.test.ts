/**
 * Grid layout math — property tests.
 *
 *
 * Validates:
 * 1. Column count is always in [1, maxColumns] and columns never overflow
 *    the container
 * 2. dedupe → chunk → flatten is identity on ids (order preserved)
 * 3. Row-height estimates are positive, finite, and monotonic in width
 * 4. shouldLoadMore threshold semantics
 * 5. computeRange returns the inclusive slice between anchor and target
 */

import { describe, it, expect } from 'vitest';
import * as fc from 'fast-check';
import {
  computeColumnCount,
  computeColumnWidth,
  estimateRowHeight,
  dedupeById,
  chunkIntoRows,
} from '../layoutMath';
import { shouldLoadMore } from '../useInfiniteScrollTrigger';
import { computeRange } from '../useRangeSelection';
import type { AspectRatio } from '../../types';

const widthArb = fc.integer({ min: 1, max: 10_000 });
const minWidthArb = fc.integer({ min: 50, max: 500 });
const gapArb = fc.integer({ min: 0, max: 64 });
const maxColumnsArb = fc.integer({ min: 1, max: 12 });

describe('computeColumnCount / computeColumnWidth', () => {
  it('count ∈ [1, maxColumns] and columns + gaps never overflow (property)', () => {
    fc.assert(
      fc.property(widthArb, minWidthArb, gapArb, maxColumnsArb, (width, min, gap, max) => {
        const count = computeColumnCount(width, min, gap, max);
        expect(count).toBeGreaterThanOrEqual(1);
        expect(count).toBeLessThanOrEqual(max);

        const columnWidth = computeColumnWidth(width, count, gap);
        expect(columnWidth).toBeGreaterThanOrEqual(0);
        // For multi-column layouts the columns fit the container exactly.
        if (count > 1) {
          expect(columnWidth * count + gap * (count - 1)).toBeLessThanOrEqual(width + 0.001);
          // And each column still satisfies the min width (that's WHY the
          // count was chosen).
          expect(columnWidth).toBeGreaterThanOrEqual(min);
        }
      }),
      { numRuns: 300 }
    );
  });

  it('degenerate inputs yield a single column', () => {
    expect(computeColumnCount(0, 240, 16, 8)).toBe(1);
    expect(computeColumnCount(-100, 240, 16, 8)).toBe(1);
    expect(computeColumnCount(100, 240, 16, 8)).toBe(1);
  });
});

describe('dedupeById + chunkIntoRows', () => {
  const itemArb = fc.record({ id: fc.string({ minLength: 1, maxLength: 6 }) });

  it('dedupe → chunk → flatten is identity on unique ids, order preserved (property)', () => {
    fc.assert(
      fc.property(
        fc.array(itemArb, { maxLength: 100 }),
        fc.integer({ min: 1, max: 10 }),
        (items, cols) => {
          const deduped = dedupeById(items);

          // No duplicates, order of first occurrence preserved.
          const ids = deduped.map((i) => i.id);
          expect(new Set(ids).size).toBe(ids.length);
          const firstSeen: string[] = [];
          for (const item of items) {
            if (!firstSeen.includes(item.id)) firstSeen.push(item.id);
          }
          expect(ids).toEqual(firstSeen);

          // Chunking partitions without loss or reorder.
          const rows = chunkIntoRows(deduped, cols);
          expect(rows.flat()).toEqual(deduped);
          for (const row of rows.slice(0, -1)) {
            expect(row.length).toBe(cols);
          }
          if (rows.length > 0) {
            expect(rows[rows.length - 1].length).toBeGreaterThanOrEqual(1);
            expect(rows[rows.length - 1].length).toBeLessThanOrEqual(cols);
          }
        }
      ),
      { numRuns: 300 }
    );
  });
});

describe('estimateRowHeight', () => {
  const ratios: AspectRatio[] = ['portrait', 'square', 'landscape'];

  it('is positive, finite, and monotonic in column width (property)', () => {
    fc.assert(
      fc.property(
        fc.integer({ min: 100, max: 800 }),
        fc.integer({ min: 1, max: 400 }),
        fc.constantFrom(...ratios),
        fc.boolean(),
        fc.integer({ min: 0, max: 10 }),
        fc.boolean(),
        (width, delta, aspectRatio, showMetadata, fieldCount, hasActionBar) => {
          const base = estimateRowHeight({
            columnWidth: width,
            aspectRatio,
            showMetadata,
            visibleFieldCount: fieldCount,
            hasActionBar,
          });
          const wider = estimateRowHeight({
            columnWidth: width + delta,
            aspectRatio,
            showMetadata,
            visibleFieldCount: fieldCount,
            hasActionBar,
          });
          expect(Number.isFinite(base)).toBe(true);
          expect(base).toBeGreaterThan(0);
          expect(wider).toBeGreaterThanOrEqual(base);
        }
      ),
      { numRuns: 200 }
    );
  });

  it('portrait media is taller than landscape at equal width', () => {
    const opts = {
      columnWidth: 240,
      showMetadata: false,
      visibleFieldCount: 0,
      hasActionBar: false,
    };
    expect(estimateRowHeight({ ...opts, aspectRatio: 'portrait' })).toBeGreaterThan(
      estimateRowHeight({ ...opts, aspectRatio: 'landscape' })
    );
  });
});

describe('shouldLoadMore', () => {
  it('fires exactly within the threshold window (property)', () => {
    fc.assert(
      fc.property(
        fc.integer({ min: 0, max: 500 }),
        fc.integer({ min: 1, max: 500 }),
        fc.boolean(),
        fc.boolean(),
        fc.integer({ min: 0, max: 5 }),
        (lastVisible, rowCount, hasNextPage, isFetching, threshold) => {
          const result = shouldLoadMore({
            lastVisibleRowIndex: lastVisible,
            rowCount,
            hasNextPage,
            isFetchingNextPage: isFetching,
            threshold,
          });
          const expected = hasNextPage && !isFetching && lastVisible >= rowCount - 1 - threshold;
          expect(result).toBe(expected);
        }
      ),
      { numRuns: 300 }
    );
  });

  it('never fires without a next page, while fetching, or with no rows', () => {
    expect(
      shouldLoadMore({
        lastVisibleRowIndex: 99,
        rowCount: 100,
        hasNextPage: false,
        isFetchingNextPage: false,
      })
    ).toBe(false);
    expect(
      shouldLoadMore({
        lastVisibleRowIndex: 99,
        rowCount: 100,
        hasNextPage: true,
        isFetchingNextPage: true,
      })
    ).toBe(false);
    expect(
      shouldLoadMore({
        lastVisibleRowIndex: undefined,
        rowCount: 100,
        hasNextPage: true,
        isFetchingNextPage: false,
      })
    ).toBe(false);
    expect(
      shouldLoadMore({
        lastVisibleRowIndex: 0,
        rowCount: 0,
        hasNextPage: true,
        isFetchingNextPage: false,
      })
    ).toBe(false);
  });
});

describe('computeRange', () => {
  const idsArb = fc
    .array(fc.string({ minLength: 1, maxLength: 8 }), { minLength: 1, maxLength: 50 })
    .map((arr) => Array.from(new Set(arr)));

  it('returns the inclusive slice between anchor and target, direction-agnostic (property)', () => {
    fc.assert(
      fc.property(
        idsArb.chain((ids) =>
          fc.tuple(
            fc.constant(ids),
            fc.integer({ min: 0, max: ids.length - 1 }),
            fc.integer({ min: 0, max: ids.length - 1 })
          )
        ),
        ([ids, ai, bi]) => {
          const range = computeRange(ids, ids[ai], ids[bi]);
          expect(range).not.toBeNull();
          const [lo, hi] = ai < bi ? [ai, bi] : [bi, ai];
          expect(range).toEqual(ids.slice(lo, hi + 1));
          // Both endpoints included.
          expect(range).toContain(ids[ai]);
          expect(range).toContain(ids[bi]);
        }
      ),
      { numRuns: 300 }
    );
  });

  it('returns null when the anchor or target left the list', () => {
    expect(computeRange(['a', 'b'], 'ghost', 'a')).toBeNull();
    expect(computeRange(['a', 'b'], 'a', 'ghost')).toBeNull();
  });
});
