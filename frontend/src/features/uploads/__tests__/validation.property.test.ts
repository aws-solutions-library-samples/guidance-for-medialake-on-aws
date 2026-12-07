/**
 * Property test for file validation
 * File Validation Correctness
 *
 * For any file metadata (name, type, size), the validation function SHALL accept
 * the file if and only if the type matches allowed types (image/*, audio/*, video/*)
 * AND the size is between 1 byte and 5GB inclusive.
 */

import { describe, it, expect } from 'vitest';
import * as fc from 'fast-check';
import { validateFile, ASSET_UPLOAD_CONFIG } from '../config/upload-configs';

// Valid MIME types that should be accepted
const validMimeTypes = [
  'image/jpeg',
  'image/png',
  'image/gif',
  'image/webp',
  'image/svg+xml',
  'audio/mpeg',
  'audio/wav',
  'audio/ogg',
  'audio/mp3',
  'video/mp4',
  'video/webm',
  'video/quicktime',
  'video/x-msvideo',
];

// Invalid MIME types that should be rejected
const invalidMimeTypes = [
  'application/pdf',
  'application/json',
  'text/plain',
  'text/html',
  'application/zip',
  'application/octet-stream',
];

describe('File Validation Correctness', () => {
  it('should accept files with valid types and sizes', () => {
    fc.assert(
      fc.property(
        fc.record({
          name: fc.string({ minLength: 1, maxLength: 255 }),
          type: fc.constantFrom(...validMimeTypes),
          size: fc.integer({ min: 1, max: ASSET_UPLOAD_CONFIG.maxFileSize }),
        }),
        (file) => {
          const error = validateFile(file, ASSET_UPLOAD_CONFIG);
          expect(error).toBeNull();
        }
      ),
      { numRuns: 100 }
    );
  });

  it('should reject files with invalid types', () => {
    fc.assert(
      fc.property(
        fc.record({
          name: fc.string({ minLength: 1, maxLength: 255 }),
          type: fc.constantFrom(...invalidMimeTypes),
          size: fc.integer({ min: 1, max: ASSET_UPLOAD_CONFIG.maxFileSize }),
        }),
        (file) => {
          const error = validateFile(file, ASSET_UPLOAD_CONFIG);
          expect(error).not.toBeNull();
          expect(error).toContain('not allowed');
        }
      ),
      { numRuns: 100 }
    );
  });

  it('should reject files that are too large', () => {
    fc.assert(
      fc.property(
        fc.record({
          name: fc.string({ minLength: 1, maxLength: 255 }),
          type: fc.constantFrom(...validMimeTypes),
          size: fc.integer({
            min: ASSET_UPLOAD_CONFIG.maxFileSize + 1,
            max: ASSET_UPLOAD_CONFIG.maxFileSize * 2,
          }),
        }),
        (file) => {
          const error = validateFile(file, ASSET_UPLOAD_CONFIG);
          expect(error).not.toBeNull();
          expect(error).toContain('exceeds maximum size');
        }
      ),
      { numRuns: 100 }
    );
  });

  it('should reject empty files (size 0)', () => {
    fc.assert(
      fc.property(
        fc.record({
          name: fc.string({ minLength: 1, maxLength: 255 }),
          type: fc.constantFrom(...validMimeTypes),
          size: fc.constant(0),
        }),
        (file) => {
          const error = validateFile(file, ASSET_UPLOAD_CONFIG);
          expect(error).not.toBeNull();
          expect(error).toContain('empty');
        }
      ),
      { numRuns: 100 }
    );
  });

  it('should accept files at exactly the size limit', () => {
    const file = {
      name: 'test.jpg',
      type: 'image/jpeg',
      size: ASSET_UPLOAD_CONFIG.maxFileSize,
    };
    const error = validateFile(file, ASSET_UPLOAD_CONFIG);
    expect(error).toBeNull();
  });

  it('should reject files one byte over the size limit', () => {
    const file = {
      name: 'test.jpg',
      type: 'image/jpeg',
      size: ASSET_UPLOAD_CONFIG.maxFileSize + 1,
    };
    const error = validateFile(file, ASSET_UPLOAD_CONFIG);
    expect(error).not.toBeNull();
  });
});
