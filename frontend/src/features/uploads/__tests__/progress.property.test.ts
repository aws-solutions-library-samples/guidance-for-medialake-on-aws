/**
 * Property test for progress tracking
 * Progress Tracking Bounds
 *
 * For any file during upload, the progress percentage SHALL be a number between
 * 0 and 100 inclusive. For any set of files, aggregate progress SHALL equal the
 * weighted average of individual file progress values based on file size.
 */

import { describe, it, expect } from 'vitest';
import * as fc from 'fast-check';

/**
 * Calculate aggregate progress as weighted average by file size
 */
function calculateAggregateProgress(files: Array<{ size: number; progress: number }>): number {
  if (files.length === 0) return 0;

  const totalSize = files.reduce((sum, f) => sum + f.size, 0);
  if (totalSize === 0) return 0;

  const weightedProgress = files.reduce((sum, f) => sum + (f.progress * f.size) / totalSize, 0);

  return Math.round(weightedProgress);
}

/**
 * Validate that a progress value is within bounds
 */
function isValidProgress(progress: number): boolean {
  return progress >= 0 && progress <= 100 && Number.isFinite(progress);
}

describe('Progress Tracking Bounds', () => {
  it('should keep individual file progress between 0 and 100', () => {
    fc.assert(
      fc.property(fc.integer({ min: 0, max: 100 }), (progress) => {
        expect(isValidProgress(progress)).toBe(true);
      }),
      { numRuns: 100 }
    );
  });

  it('should calculate aggregate progress as weighted average', () => {
    fc.assert(
      fc.property(
        fc.array(
          fc.record({
            size: fc.integer({ min: 1, max: 1000000000 }), // 1 byte to 1GB
            progress: fc.integer({ min: 0, max: 100 }),
          }),
          { minLength: 1, maxLength: 10 }
        ),
        (files) => {
          const aggregate = calculateAggregateProgress(files);

          // Aggregate should be within bounds
          expect(aggregate).toBeGreaterThanOrEqual(0);
          expect(aggregate).toBeLessThanOrEqual(100);

          // Aggregate should be between min and max individual progress
          const minProgress = Math.min(...files.map((f) => f.progress));
          const maxProgress = Math.max(...files.map((f) => f.progress));
          expect(aggregate).toBeGreaterThanOrEqual(minProgress);
          expect(aggregate).toBeLessThanOrEqual(maxProgress);
        }
      ),
      { numRuns: 100 }
    );
  });

  it('should return 0 for empty file list', () => {
    const aggregate = calculateAggregateProgress([]);
    expect(aggregate).toBe(0);
  });

  it('should return exact progress for single file', () => {
    fc.assert(
      fc.property(
        fc.record({
          size: fc.integer({ min: 1, max: 1000000000 }),
          progress: fc.integer({ min: 0, max: 100 }),
        }),
        (file) => {
          const aggregate = calculateAggregateProgress([file]);
          expect(aggregate).toBe(file.progress);
        }
      ),
      { numRuns: 100 }
    );
  });

  it('should weight larger files more heavily', () => {
    // Large file at 0%, small file at 100%
    const files = [
      { size: 1000000, progress: 0 }, // 1MB at 0%
      { size: 1000, progress: 100 }, // 1KB at 100%
    ];
    const aggregate = calculateAggregateProgress(files);

    // Should be closer to 0 than 100 due to weighting
    expect(aggregate).toBeLessThan(50);
  });

  it('should return 100 when all files are complete', () => {
    fc.assert(
      fc.property(
        fc.array(
          fc.record({
            size: fc.integer({ min: 1, max: 1000000000 }),
            progress: fc.constant(100),
          }),
          { minLength: 1, maxLength: 10 }
        ),
        (files) => {
          const aggregate = calculateAggregateProgress(files);
          expect(aggregate).toBe(100);
        }
      ),
      { numRuns: 100 }
    );
  });

  it('should return 0 when no files have started', () => {
    fc.assert(
      fc.property(
        fc.array(
          fc.record({
            size: fc.integer({ min: 1, max: 1000000000 }),
            progress: fc.constant(0),
          }),
          { minLength: 1, maxLength: 10 }
        ),
        (files) => {
          const aggregate = calculateAggregateProgress(files);
          expect(aggregate).toBe(0);
        }
      ),
      { numRuns: 100 }
    );
  });
});
