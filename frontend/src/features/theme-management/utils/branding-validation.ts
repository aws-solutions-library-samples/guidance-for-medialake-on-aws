/**
 * Branding asset validation utilities.
 *
 * Validates file uploads for tenant branding assets (favicon, small logo, full logo)
 * against type, size, and dimension constraints. Extracted as a pure utility so it
 * can be tested independently via property-based tests.
 */

// Types

export type BrandingAssetType = 'favicon' | 'smallLogo' | 'fullLogo';

export interface BrandingConstraints {
  readonly allowedTypes: readonly string[];
  readonly allowedExtensions: readonly string[];
  readonly maxSizeBytes: number;
  readonly maxSizeLabel: string;
  readonly maxWidth: number;
  readonly maxHeight: number;
  readonly minWidth?: number;
  readonly minHeight?: number;
  readonly requireSquare?: boolean;
}

export type BrandingValidationErrorCode =
  | 'INVALID_TYPE'
  | 'FILE_TOO_LARGE'
  | 'DIMENSIONS_EXCEEDED'
  | 'DIMENSIONS_TOO_SMALL'
  | 'NOT_SQUARE';

export interface BrandingValidationError {
  readonly code: BrandingValidationErrorCode;
  readonly params: Record<string, string | number>;
}

export interface BrandingValidationResult {
  readonly valid: boolean;
  readonly error?: BrandingValidationError;
}

// Constraints per asset type

export const BRANDING_CONSTRAINTS: Record<BrandingAssetType, BrandingConstraints> = {
  favicon: {
    allowedTypes: ['image/x-icon', 'image/vnd.microsoft.icon', 'image/png', 'image/svg+xml'],
    allowedExtensions: ['.ico', '.png', '.svg'],
    maxSizeBytes: 256 * 1024, // 256 KB
    maxSizeLabel: '256 KB',
    maxWidth: 512,
    maxHeight: 512,
    minWidth: 32,
    minHeight: 32,
    requireSquare: true,
  },
  smallLogo: {
    allowedTypes: ['image/png', 'image/svg+xml'],
    allowedExtensions: ['.png', '.svg'],
    maxSizeBytes: 500 * 1024, // 500 KB
    maxSizeLabel: '500 KB',
    maxWidth: 1000,
    maxHeight: 1000,
  },
  fullLogo: {
    allowedTypes: ['image/png', 'image/svg+xml'],
    allowedExtensions: ['.png', '.svg'],
    maxSizeBytes: 1 * 1024 * 1024, // 1 MB
    maxSizeLabel: '1 MB',
    maxWidth: 2000,
    maxHeight: 2000,
  },
};

// Validation function

/**
 * Validate a branding file against the constraints for the given asset type.
 *
 * This is a pure function that checks file metadata (MIME type, size, dimensions)
 * without reading the actual file. Dimension validation requires the caller to
 * provide width/height (obtained via Image load or similar).
 */
export function validateBrandingFile(
  assetType: BrandingAssetType,
  file: { type: string; size: number },
  dimensions?: { width: number; height: number }
): BrandingValidationResult {
  const constraints = BRANDING_CONSTRAINTS[assetType];

  // 1. Validate MIME type
  if (!constraints.allowedTypes.includes(file.type)) {
    return {
      valid: false,
      error: {
        code: 'INVALID_TYPE',
        params: { formats: constraints.allowedExtensions.join(', ') },
      },
    };
  }

  // 2. Validate file size
  if (file.size > constraints.maxSizeBytes) {
    return {
      valid: false,
      error: {
        code: 'FILE_TOO_LARGE',
        params: { maxSize: constraints.maxSizeLabel },
      },
    };
  }

  // 3. Validate dimensions (if provided — SVGs may not have intrinsic dimensions)
  if (dimensions) {
    // Check minimum dimensions
    if (constraints.minWidth && dimensions.width < constraints.minWidth) {
      return {
        valid: false,
        error: {
          code: 'DIMENSIONS_TOO_SMALL',
          params: {
            minWidth: constraints.minWidth,
            minHeight: constraints.minHeight ?? constraints.minWidth,
          },
        },
      };
    }
    if (constraints.minHeight && dimensions.height < constraints.minHeight) {
      return {
        valid: false,
        error: {
          code: 'DIMENSIONS_TOO_SMALL',
          params: {
            minWidth: constraints.minWidth ?? constraints.minHeight,
            minHeight: constraints.minHeight,
          },
        },
      };
    }

    // Check maximum dimensions
    if (dimensions.width > constraints.maxWidth || dimensions.height > constraints.maxHeight) {
      return {
        valid: false,
        error: {
          code: 'DIMENSIONS_EXCEEDED',
          params: {
            maxWidth: constraints.maxWidth,
            maxHeight: constraints.maxHeight,
          },
        },
      };
    }

    // Check square requirement
    if (constraints.requireSquare && dimensions.width !== dimensions.height) {
      return {
        valid: false,
        error: {
          code: 'NOT_SQUARE',
          params: {
            width: dimensions.width,
            height: dimensions.height,
          },
        },
      };
    }
  }

  return { valid: true };
}
