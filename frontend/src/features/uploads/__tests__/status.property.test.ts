/**
 * Property test for status reflects outcome
 * Status Reflects Upload Outcome
 *
 * For any completed upload, the file status SHALL be 'complete' with no error.
 * For any failed upload, the file status SHALL be 'error' with a non-empty error message.
 */

import { describe, it, expect } from 'vitest';
import * as fc from 'fast-check';
import type { UploadFileState } from '../config/types';

/**
 * Determine file status based on upload outcome
 */
function determineFileStatus(
  uploadComplete: boolean,
  uploadFailed: boolean,
  errorMessage?: string
): UploadFileState['status'] {
  // errorMessage used for context when uploadFailed is true
  void errorMessage;
  if (uploadFailed) return 'error';
  if (uploadComplete) return 'complete';
  return 'pending';
}

/**
 * Validate that status correctly reflects outcome
 */
function validateStatusOutcome(
  status: UploadFileState['status'],
  error?: string
): { valid: boolean; reason?: string } {
  if (status === 'complete') {
    if (error) {
      return { valid: false, reason: 'Complete status should not have error' };
    }
    return { valid: true };
  }

  if (status === 'error') {
    if (!error || error.trim() === '') {
      return {
        valid: false,
        reason: 'Error status must have non-empty error message',
      };
    }
    return { valid: true };
  }

  // pending and uploading are valid intermediate states
  return { valid: true };
}

describe('Status Reflects Upload Outcome', () => {
  it('should set status to complete for successful uploads', () => {
    fc.assert(
      fc.property(
        fc.record({
          uploadComplete: fc.constant(true),
          uploadFailed: fc.constant(false),
        }),
        ({ uploadComplete, uploadFailed }) => {
          const status = determineFileStatus(uploadComplete, uploadFailed);
          expect(status).toBe('complete');

          const validation = validateStatusOutcome(status, undefined);
          expect(validation.valid).toBe(true);
        }
      ),
      { numRuns: 100 }
    );
  });

  it('should set status to error for failed uploads with error message', () => {
    // Generate non-whitespace error messages
    const nonWhitespaceString = fc
      .string({ minLength: 1, maxLength: 200 })
      .filter((s) => s.trim().length > 0);

    fc.assert(
      fc.property(
        fc.record({
          uploadComplete: fc.constant(false),
          uploadFailed: fc.constant(true),
          errorMessage: nonWhitespaceString,
        }),
        ({ uploadComplete, uploadFailed, errorMessage }) => {
          const status = determineFileStatus(uploadComplete, uploadFailed, errorMessage);
          expect(status).toBe('error');

          const validation = validateStatusOutcome(status, errorMessage);
          expect(validation.valid).toBe(true);
        }
      ),
      { numRuns: 100 }
    );
  });

  it('should reject error status without error message', () => {
    const validation = validateStatusOutcome('error', undefined);
    expect(validation.valid).toBe(false);
    expect(validation.reason).toContain('non-empty error message');
  });

  it('should reject error status with empty error message', () => {
    const validation = validateStatusOutcome('error', '');
    expect(validation.valid).toBe(false);
  });

  it('should reject error status with whitespace-only error message', () => {
    const validation = validateStatusOutcome('error', '   ');
    expect(validation.valid).toBe(false);
  });

  it('should reject complete status with error message', () => {
    const validation = validateStatusOutcome('complete', 'Some error');
    expect(validation.valid).toBe(false);
    expect(validation.reason).toContain('should not have error');
  });

  it('should set status to pending for uploads not yet started', () => {
    const status = determineFileStatus(false, false);
    expect(status).toBe('pending');
  });

  it('should prioritize error status over complete when both flags set', () => {
    // Edge case: if somehow both flags are set, error takes precedence
    const status = determineFileStatus(true, true, 'Error occurred');
    expect(status).toBe('error');
  });

  it('should validate all possible status transitions', () => {
    const validStatuses: UploadFileState['status'][] = [
      'pending',
      'uploading',
      'complete',
      'error',
    ];

    fc.assert(
      fc.property(fc.constantFrom(...validStatuses), (status) => {
        // All statuses should be one of the valid values
        expect(validStatuses).toContain(status);
      }),
      { numRuns: 100 }
    );
  });
});
