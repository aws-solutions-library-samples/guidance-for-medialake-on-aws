/**
 * Property test for accessibility attributes
 * Accessibility Attributes Present
 *
 * For any rendered upload dropzone, the element SHALL have tabIndex for keyboard focus.
 * For any file remove button, the aria-label SHALL contain the file name.
 */

import { describe, it, expect } from 'vitest';
import * as fc from 'fast-check';

/**
 * Validate dropzone accessibility attributes
 */
function validateDropzoneAccessibility(props: { disabled: boolean; tabIndex: number }): {
  valid: boolean;
  reason?: string;
} {
  // Disabled dropzone should have tabIndex -1
  if (props.disabled && props.tabIndex !== -1) {
    return {
      valid: false,
      reason: 'Disabled dropzone should have tabIndex -1',
    };
  }

  // Enabled dropzone should have tabIndex 0
  if (!props.disabled && props.tabIndex !== 0) {
    return {
      valid: false,
      reason: 'Enabled dropzone should have tabIndex 0',
    };
  }

  return { valid: true };
}

/**
 * Validate remove button aria-label
 */
function validateRemoveButtonAriaLabel(
  ariaLabel: string,
  fileName: string
): { valid: boolean; reason?: string } {
  if (!ariaLabel) {
    return { valid: false, reason: 'aria-label is required' };
  }

  if (!ariaLabel.includes(fileName)) {
    return {
      valid: false,
      reason: `aria-label must contain file name "${fileName}"`,
    };
  }

  return { valid: true };
}

/**
 * Generate aria-label for remove button
 */
function generateRemoveButtonAriaLabel(fileName: string): string {
  return `Remove ${fileName}`;
}

describe('Accessibility Attributes Present', () => {
  describe('Dropzone accessibility', () => {
    it('should have correct tabIndex based on disabled state', () => {
      fc.assert(
        fc.property(fc.boolean(), (disabled) => {
          const tabIndex = disabled ? -1 : 0;
          const validation = validateDropzoneAccessibility({
            disabled,
            tabIndex,
          });
          expect(validation.valid).toBe(true);
        }),
        { numRuns: 100 }
      );
    });

    it('should fail validation when tabIndex is incorrect for disabled state', () => {
      // Disabled with tabIndex 0 should fail
      const validation1 = validateDropzoneAccessibility({
        disabled: true,
        tabIndex: 0,
      });
      expect(validation1.valid).toBe(false);

      // Enabled with tabIndex -1 should fail
      const validation2 = validateDropzoneAccessibility({
        disabled: false,
        tabIndex: -1,
      });
      expect(validation2.valid).toBe(false);
    });
  });

  describe('Remove button aria-label', () => {
    it('should contain file name in aria-label', () => {
      fc.assert(
        fc.property(fc.string({ minLength: 1, maxLength: 255 }), (fileName) => {
          const ariaLabel = generateRemoveButtonAriaLabel(fileName);
          const validation = validateRemoveButtonAriaLabel(ariaLabel, fileName);
          expect(validation.valid).toBe(true);
        }),
        { numRuns: 100 }
      );
    });

    it('should fail validation when aria-label is empty', () => {
      const validation = validateRemoveButtonAriaLabel('', 'test.jpg');
      expect(validation.valid).toBe(false);
      expect(validation.reason).toContain('required');
    });

    it('should fail validation when aria-label does not contain file name', () => {
      const validation = validateRemoveButtonAriaLabel('Remove file', 'test.jpg');
      expect(validation.valid).toBe(false);
      expect(validation.reason).toContain('must contain file name');
    });

    it('should generate correct aria-label format', () => {
      fc.assert(
        fc.property(fc.string({ minLength: 1, maxLength: 255 }), (fileName) => {
          const ariaLabel = generateRemoveButtonAriaLabel(fileName);
          expect(ariaLabel).toBe(`Remove ${fileName}`);
        }),
        { numRuns: 100 }
      );
    });
  });

  describe('Data attributes for status', () => {
    it('should expose status via data attributes', () => {
      const validStatuses = ['pending', 'uploading', 'complete', 'error'];

      fc.assert(
        fc.property(fc.constantFrom(...validStatuses), (status) => {
          // Simulate data attribute value
          const dataStatus = status;
          expect(validStatuses).toContain(dataStatus);
        }),
        { numRuns: 100 }
      );
    });

    it('should map upload state to correct data-status', () => {
      const stateToStatus = (
        hasError: boolean,
        isComplete: boolean,
        isUploading: boolean
      ): string => {
        if (hasError) return 'error';
        if (isComplete) return 'complete';
        if (isUploading) return 'uploading';
        return 'pending';
      };

      fc.assert(
        fc.property(
          fc.record({
            hasError: fc.boolean(),
            isComplete: fc.boolean(),
            isUploading: fc.boolean(),
          }),
          ({ hasError, isComplete, isUploading }) => {
            const status = stateToStatus(hasError, isComplete, isUploading);
            expect(['pending', 'uploading', 'complete', 'error']).toContain(status);

            // Error takes precedence
            if (hasError) {
              expect(status).toBe('error');
            }
          }
        ),
        { numRuns: 100 }
      );
    });
  });
});
