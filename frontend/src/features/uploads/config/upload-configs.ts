/**
 * Upload configuration constants
 * Requirements: 7.1
 */

import { EXTENSION_FILE_TYPES, resolveFileType } from './mime-types';
import type { UploadConfig } from './types';

/**
 * Multipart threshold: 100 MiB
 * Files larger than this will use multipart upload
 */
export const MULTIPART_THRESHOLD = 100 * 1024 * 1024;

/** Upper bound for env-configured request concurrency — beyond this the
 * browser connection pool + control-plane rate limits dominate anyway. */
export const MAX_UPLOAD_CONCURRENCY = 64;

/**
 * Parse a bounded positive integer from an env value, falling back on empty,
 * non-numeric, zero, negative, fractional, or out-of-range input — a malformed
 * VITE_UPLOAD_CONCURRENCY must never hand Uppy a 0/NaN/unbounded request limit.
 * (Number.isInteger already excludes non-finite values.)
 */
export function parsePositiveInt(raw: unknown, fallback: number): number {
  const value = Number(raw);
  return Number.isInteger(value) && value > 0 && value <= MAX_UPLOAD_CONCURRENCY ? value : fallback;
}

/**
 * Asset upload configuration
 * - maxFiles: 100 files per batch
 * - maxFileSize: 5 GiB
 * - allowedTypes: images, audio, video, plus explicit extensions for professional
 *   formats the browser cannot type (EXR, DPX, HDR, TGA, camera RAW, ...). Without
 *   those extension entries a `File` with an empty `type` fails the MIME globs and
 *   cannot be selected at all.
 * - multipartThreshold: 100 MiB
 *
 * Control-plane calls go through the shared authenticated `api` client
 * (`uploads/*` routes) — no per-config endpoint.
 */
export const ASSET_UPLOAD_CONFIG: UploadConfig = {
  context: 'assets',
  maxFiles: 500,
  maxFileSize: 5 * 1024 * 1024 * 1024, // 5 GiB
  allowedTypes: ['image/*', 'audio/*', 'video/*', ...EXTENSION_FILE_TYPES],
  multipartThreshold: MULTIPART_THRESHOLD,
  // Transfer parallelism (Upload Service v2). `limit` bounds @uppy/aws-s3's
  // shared RateLimitedQueue of upload-related REQUESTS (presigns, part PUTs,
  // completes) — it is the request-concurrency dial, not a literal browser-
  // connection or file-level parallelism guarantee; actual in-flight files
  // also depend on the browser pool and per-file request fan-out.
  // Env-overridable for deployment tuning (bounded — see parsePositiveInt).
  limit: parsePositiveInt(import.meta.env.VITE_UPLOAD_CONCURRENCY, 12),
  // Per-chunk retry backoff (ms); also applies to signPart. Uppy treats these
  // as the intervals between automatic retries of a failed chunk.
  retryDelays: [0, 1000, 3000, 5000],
};

/**
 * Validate file against upload config
 * Returns null if valid, error message if invalid
 */
export function validateFile(
  file: { name: string; type: string; size: number },
  config: UploadConfig
): string | null {
  // Check file size
  if (file.size <= 0) {
    return 'File is empty';
  }
  if (file.size > config.maxFileSize) {
    const maxSizeGB = config.maxFileSize / (1024 * 1024 * 1024);
    return `File exceeds maximum size of ${maxSizeGB}GB`;
  }

  // Check file type. Resolved from the extension when the browser could not type
  // the file, so an .exr/.dpx/.cr3 with an empty `type` is judged on what it
  // actually is rather than rejected outright.
  const effectiveType = resolveFileType(file);
  const isAllowedType = config.allowedTypes.some((allowedType) => {
    if (allowedType.startsWith('.')) {
      return file.name.toLowerCase().endsWith(allowedType);
    }
    if (allowedType.endsWith('/*')) {
      // Wildcard match (e.g., 'image/*')
      const prefix = allowedType.slice(0, -2);
      return effectiveType.startsWith(prefix);
    }
    return effectiveType === allowedType;
  });

  if (!isAllowedType) {
    return `File type ${effectiveType || file.type} not allowed`;
  }

  return null;
}

/**
 * Determine if file should use multipart upload
 */
export function shouldUseMultipart(
  fileSize: number,
  threshold: number = MULTIPART_THRESHOLD
): boolean {
  return fileSize > threshold;
}
