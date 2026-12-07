import { describe, it, expect } from 'vitest';
import fc from 'fast-check';
import {
  validateBrandingFile,
  BRANDING_CONSTRAINTS,
  type BrandingAssetType,
} from '../branding-validation';

// Property-Based Tests — Branding Upload Validation

/**
 * Generate a valid MIME type for the given asset type.
 * Uses `fc.constantFrom` seeded from the constraints.
 */
function arbValidMimeType(assetType: BrandingAssetType) {
  const types = BRANDING_CONSTRAINTS[assetType].allowedTypes;
  return fc.constantFrom(...types);
}

/**
 * Generate an invalid MIME type — a string NOT in the allowed list for the asset type.
 */
function arbInvalidMimeType(assetType: BrandingAssetType) {
  const allowed = new Set(BRANDING_CONSTRAINTS[assetType].allowedTypes);
  return fc
    .constantFrom(
      'image/jpeg',
      'image/gif',
      'image/webp',
      'image/bmp',
      'image/tiff',
      'application/pdf',
      'text/plain',
      'video/mp4'
    )
    .filter((t) => !allowed.has(t));
}

/**
 * Generate a file size within the allowed limit (1 byte to maxSizeBytes).
 */
function arbValidSize(assetType: BrandingAssetType) {
  const max = BRANDING_CONSTRAINTS[assetType].maxSizeBytes;
  return fc.integer({ min: 1, max });
}

/**
 * Generate a file size exceeding the allowed limit.
 */
function arbOversizedFile(assetType: BrandingAssetType) {
  const max = BRANDING_CONSTRAINTS[assetType].maxSizeBytes;
  return fc.integer({ min: max + 1, max: max * 10 });
}

/**
 * Generate valid dimensions for the given asset type.
 * For favicon: square, between minWidth and maxWidth.
 * For others: width ≤ maxWidth, height ≤ maxHeight, both ≥ 1.
 */
function arbValidDimensions(assetType: BrandingAssetType) {
  const c = BRANDING_CONSTRAINTS[assetType];
  if (c.requireSquare) {
    const minDim = c.minWidth ?? 1;
    return fc.integer({ min: minDim, max: c.maxWidth }).map((side) => ({
      width: side,
      height: side,
    }));
  }
  return fc.record({
    width: fc.integer({ min: 1, max: c.maxWidth }),
    height: fc.integer({ min: 1, max: c.maxHeight }),
  });
}

/**
 * Generate dimensions that exceed the max limits.
 */
function arbOversizedDimensions(assetType: BrandingAssetType) {
  const c = BRANDING_CONSTRAINTS[assetType];
  // At least one dimension exceeds the max
  return fc.oneof(
    fc.record({
      width: fc.integer({ min: c.maxWidth + 1, max: c.maxWidth * 3 }),
      height: fc.integer({ min: 1, max: c.maxHeight }),
    }),
    fc.record({
      width: fc.integer({ min: 1, max: c.maxWidth }),
      height: fc.integer({ min: c.maxHeight + 1, max: c.maxHeight * 3 }),
    })
  );
}

// Tests per asset type

describe('Branding upload validation', () => {
  describe.each<BrandingAssetType>(['favicon', 'smallLogo', 'fullLogo'])('%s', (assetType) => {
    it('accepts files meeting all constraints', () => {
      fc.assert(
        fc.property(
          arbValidMimeType(assetType),
          arbValidSize(assetType),
          arbValidDimensions(assetType),
          (mimeType, size, dimensions) => {
            const result = validateBrandingFile(assetType, { type: mimeType, size }, dimensions);
            expect(result.valid).toBe(true);
            expect(result.error).toBeUndefined();
          }
        ),
        { numRuns: 200 }
      );
    });

    it('rejects files with invalid MIME types (INVALID_TYPE)', () => {
      fc.assert(
        fc.property(arbInvalidMimeType(assetType), arbValidSize(assetType), (mimeType, size) => {
          const result = validateBrandingFile(assetType, { type: mimeType, size });
          expect(result.valid).toBe(false);
          expect(result.error?.code).toBe('INVALID_TYPE');
        }),
        { numRuns: 200 }
      );
    });

    it('rejects files exceeding size limits (FILE_TOO_LARGE)', () => {
      fc.assert(
        fc.property(arbValidMimeType(assetType), arbOversizedFile(assetType), (mimeType, size) => {
          const result = validateBrandingFile(assetType, { type: mimeType, size });
          expect(result.valid).toBe(false);
          expect(result.error?.code).toBe('FILE_TOO_LARGE');
        }),
        { numRuns: 200 }
      );
    });

    it('rejects files with dimensions exceeding limits (DIMENSIONS_EXCEEDED)', () => {
      fc.assert(
        fc.property(
          arbValidMimeType(assetType),
          arbValidSize(assetType),
          arbOversizedDimensions(assetType),
          (mimeType, size, dimensions) => {
            // For favicon with requireSquare, oversized non-square dims may trigger
            // NOT_SQUARE or DIMENSIONS_TOO_SMALL before DIMENSIONS_EXCEEDED.
            // Make dimensions square if requireSquare to isolate the size check.
            const c = BRANDING_CONSTRAINTS[assetType];
            let dims = dimensions;
            if (c.requireSquare) {
              const maxDim = Math.max(dimensions.width, dimensions.height);
              dims = { width: maxDim, height: maxDim };
            }
            // Ensure at least one dimension actually exceeds the max
            if (dims.width <= c.maxWidth && dims.height <= c.maxHeight) return;

            const result = validateBrandingFile(assetType, { type: mimeType, size }, dims);
            expect(result.valid).toBe(false);
            expect(result.error?.code).toBe('DIMENSIONS_EXCEEDED');
          }
        ),
        { numRuns: 200 }
      );
    });
  });

  // -- Favicon-specific tests --

  describe('favicon — square requirement', () => {
    it('rejects non-square dimensions (NOT_SQUARE)', () => {
      const c = BRANDING_CONSTRAINTS.favicon;
      const minDim = c.minWidth ?? 32;

      fc.assert(
        fc.property(
          arbValidMimeType('favicon'),
          arbValidSize('favicon'),
          fc.integer({ min: minDim, max: c.maxWidth }),
          fc.integer({ min: minDim, max: c.maxHeight }),
          (mimeType, size, width, height) => {
            // Only test when width !== height (non-square)
            fc.pre(width !== height);

            const result = validateBrandingFile(
              'favicon',
              { type: mimeType, size },
              { width, height }
            );
            expect(result.valid).toBe(false);
            expect(result.error?.code).toBe('NOT_SQUARE');
          }
        ),
        { numRuns: 200 }
      );
    });

    it('rejects dimensions below minimum 32×32 (DIMENSIONS_TOO_SMALL)', () => {
      fc.assert(
        fc.property(
          arbValidMimeType('favicon'),
          arbValidSize('favicon'),
          fc.integer({ min: 1, max: 31 }),
          (mimeType, size, side) => {
            // Square but below minimum
            const result = validateBrandingFile(
              'favicon',
              { type: mimeType, size },
              { width: side, height: side }
            );
            expect(result.valid).toBe(false);
            expect(result.error?.code).toBe('DIMENSIONS_TOO_SMALL');
          }
        ),
        { numRuns: 100 }
      );
    });
  });
});
