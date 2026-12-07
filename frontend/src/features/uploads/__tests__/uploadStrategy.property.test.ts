/**
 * Property test for upload strategy selection
 * Upload Strategy Selection
 *
 * For any file size and the 100MB multipart threshold, the Upload_System SHALL
 * select single-part upload when file size ≤ 100MB AND multipart upload when
 * file size > 100MB.
 */

import { describe, it, expect } from 'vitest';
import * as fc from 'fast-check';
import { shouldUseMultipart, MULTIPART_THRESHOLD } from '../config/upload-configs';

describe('Upload Strategy Selection', () => {
  it('should use single-part upload for files at or below threshold', () => {
    fc.assert(
      fc.property(
        // Generate file sizes from 1 byte to threshold (inclusive)
        fc.integer({ min: 1, max: MULTIPART_THRESHOLD }),
        (fileSize) => {
          const result = shouldUseMultipart(fileSize, MULTIPART_THRESHOLD);
          expect(result).toBe(false);
        }
      ),
      { numRuns: 100 }
    );
  });

  it('should use multipart upload for files above threshold', () => {
    fc.assert(
      fc.property(
        // Generate file sizes from threshold+1 to 5GB
        fc.integer({
          min: MULTIPART_THRESHOLD + 1,
          max: 5 * 1024 * 1024 * 1024,
        }),
        (fileSize) => {
          const result = shouldUseMultipart(fileSize, MULTIPART_THRESHOLD);
          expect(result).toBe(true);
        }
      ),
      { numRuns: 100 }
    );
  });

  it('should correctly partition all file sizes into single-part or multipart', () => {
    fc.assert(
      fc.property(
        // Generate any valid file size (1 byte to 5GB)
        fc.integer({ min: 1, max: 5 * 1024 * 1024 * 1024 }),
        (fileSize) => {
          const isMultipart = shouldUseMultipart(fileSize, MULTIPART_THRESHOLD);

          // Verify the invariant: multipart iff size > threshold
          if (fileSize > MULTIPART_THRESHOLD) {
            expect(isMultipart).toBe(true);
          } else {
            expect(isMultipart).toBe(false);
          }
        }
      ),
      { numRuns: 100 }
    );
  });

  it('should handle boundary case at exactly threshold', () => {
    // Exactly at threshold should be single-part
    expect(shouldUseMultipart(MULTIPART_THRESHOLD, MULTIPART_THRESHOLD)).toBe(false);
    // One byte over should be multipart
    expect(shouldUseMultipart(MULTIPART_THRESHOLD + 1, MULTIPART_THRESHOLD)).toBe(true);
  });
});
