/**
 * Property-Based Tests for Metadata Formatters
 *
 * Duration Formatting
 *
 * File Size Formatting
 */

import { describe, it, expect } from 'vitest';
import * as fc from 'fast-check';
import { formatDuration, formatFileSize } from '../../utils/metadata-formatters';

describe('Metadata Formatters - Property Tests', () => {
  describe('Duration Formatting', () => {
    /**
     * Duration Formatting
     * *For any* duration value in seconds, the formatDuration function SHALL return
     * a string in HH:MM:SS format where hours are omitted if zero.
     */
    it('should format any non-negative duration as HH:MM:SS or MM:SS', () => {
      fc.assert(
        fc.property(
          fc.nat(359999), // 0 to ~100 hours in seconds
          (seconds) => {
            const result = formatDuration(seconds);

            // Result should be a string
            expect(typeof result).toBe('string');

            // Result should match HH:MM:SS or MM:SS pattern
            const hhmmssPattern = /^\d+:\d{2}:\d{2}$/;
            const mmssPattern = /^\d{1,2}:\d{2}$/;

            expect(hhmmssPattern.test(result) || mmssPattern.test(result)).toBe(true);

            // Parse the result back and verify it represents the same duration
            const parts = result.split(':').map(Number);
            let totalSeconds: number;

            if (parts.length === 3) {
              // HH:MM:SS format
              totalSeconds = parts[0] * 3600 + parts[1] * 60 + parts[2];
            } else {
              // MM:SS format
              totalSeconds = parts[0] * 60 + parts[1];
            }

            expect(totalSeconds).toBe(Math.floor(seconds));
          }
        ),
        { numRuns: 100 }
      );
    });

    it('should omit hours when duration is less than 1 hour', () => {
      fc.assert(
        fc.property(
          fc.nat(3599), // 0 to 59:59
          (seconds) => {
            const result = formatDuration(seconds);
            const parts = result.split(':');

            // Should be MM:SS format (2 parts)
            expect(parts.length).toBe(2);
          }
        ),
        { numRuns: 100 }
      );
    });

    it('should include hours when duration is 1 hour or more', () => {
      fc.assert(
        fc.property(
          fc.integer({ min: 3600, max: 359999 }), // 1 hour to ~100 hours
          (seconds) => {
            const result = formatDuration(seconds);
            const parts = result.split(':');

            // Should be HH:MM:SS format (3 parts)
            expect(parts.length).toBe(3);
          }
        ),
        { numRuns: 100 }
      );
    });

    it('should pad minutes and seconds with leading zeros', () => {
      fc.assert(
        fc.property(fc.nat(359999), (seconds) => {
          const result = formatDuration(seconds);
          const parts = result.split(':');

          // Last two parts (minutes and seconds, or just seconds if MM:SS)
          // should always be 2 digits
          if (parts.length === 3) {
            expect(parts[1].length).toBe(2);
            expect(parts[2].length).toBe(2);
          } else {
            expect(parts[1].length).toBe(2);
          }
        }),
        { numRuns: 100 }
      );
    });
  });

  describe('File Size Formatting', () => {
    /**
     * File Size Formatting
     * *For any* file size in bytes, the formatFileSize function SHALL return
     * a human-readable string with appropriate units (B, KB, MB, GB, TB)
     * with at most 2 decimal places.
     */
    it('should format any non-negative file size with appropriate units', () => {
      fc.assert(
        fc.property(fc.nat(Number.MAX_SAFE_INTEGER), (bytes) => {
          const result = formatFileSize(bytes);

          // Result should be a string
          expect(typeof result).toBe('string');

          // Result should match pattern: number + space + unit
          const pattern = /^[\d.]+\s*(B|KB|MB|GB|TB|PB)$/;
          expect(pattern.test(result)).toBe(true);
        }),
        { numRuns: 100 }
      );
    });

    it('should use appropriate unit based on size', () => {
      fc.assert(
        fc.property(fc.nat(Number.MAX_SAFE_INTEGER), (bytes) => {
          const result = formatFileSize(bytes);

          if (bytes < 1024) {
            expect(result).toContain('B');
            expect(result).not.toContain('KB');
          } else if (bytes < 1024 * 1024) {
            expect(result).toContain('KB');
          } else if (bytes < 1024 * 1024 * 1024) {
            expect(result).toContain('MB');
          } else if (bytes < 1024 * 1024 * 1024 * 1024) {
            expect(result).toContain('GB');
          } else {
            expect(result).toMatch(/TB|PB/);
          }
        }),
        { numRuns: 100 }
      );
    });

    it('should have at most 2 decimal places', () => {
      fc.assert(
        fc.property(fc.nat(Number.MAX_SAFE_INTEGER), (bytes) => {
          const result = formatFileSize(bytes);

          // Extract the numeric part
          const numericPart = result.replace(/[^\d.]/g, '');

          // Check decimal places
          if (numericPart.includes('.')) {
            const decimalPart = numericPart.split('.')[1];
            expect(decimalPart.length).toBeLessThanOrEqual(2);
          }
        }),
        { numRuns: 100 }
      );
    });

    it('should return "0 B" for zero bytes', () => {
      const result = formatFileSize(0);
      expect(result).toBe('0 B');
    });
  });
});
