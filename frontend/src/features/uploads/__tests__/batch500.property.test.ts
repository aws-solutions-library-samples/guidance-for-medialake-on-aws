/**
 * 500-small-file batch properties (Upload Service v2 perf acceptance, in-repo half).
 *
 *
 * The full throughput proof runs against a deployed environment (e2e); these
 * properties pin the *configuration* that makes it possible:
 * - a 500-file batch of small assets is admitted (maxFiles) and every file
 *   rides the single-part fast path (no multipart round-trips below the
 *   threshold), so up to `limit` files transfer simultaneously;
 * - the parallelism knobs exist and are sane (limit > 1, bounded retries with
 *   backoff);
 * - large files still switch to multipart at the threshold.
 */

import { describe, expect, it } from 'vitest';
import fc from 'fast-check';
import {
  ASSET_UPLOAD_CONFIG,
  parsePositiveInt,
  shouldUseMultipart,
} from '../config/upload-configs';

const SMALL_FILE_MAX = 50 * 1024 * 1024; // 50 MiB — comfortably under the 100 MiB threshold

describe('500-small-file batch configuration', () => {
  it('admits a 500-file batch', () => {
    expect(ASSET_UPLOAD_CONFIG.maxFiles).toBeGreaterThanOrEqual(500);
  });

  it('every small file takes the single-part fast path', () => {
    fc.assert(
      fc.property(
        fc.array(fc.integer({ min: 1, max: SMALL_FILE_MAX }), {
          minLength: 500,
          maxLength: 500,
        }),
        (sizes) => {
          // No multipart round-trips for any of the 500 files: one presign +
          // one PUT each, so concurrency is bounded only by `limit`.
          expect(sizes.every((s) => !shouldUseMultipart(s))).toBe(true);
        }
      ),
      { numRuns: 100 }
    );
  });

  it('malformed concurrency env values fall back safely', () => {
    // CodeRabbit: 0/NaN must never reach Uppy's connection limit.
    for (const bad of ['', 'abc', '0', '-3', '2.5', undefined, null]) {
      expect(parsePositiveInt(bad, 12)).toBe(12);
    }
    expect(parsePositiveInt('8', 12)).toBe(8);
    expect(parsePositiveInt('9999', 12)).toBe(12); // above MAX_UPLOAD_CONCURRENCY
  });

  it('parallelism knobs are configured', () => {
    expect(ASSET_UPLOAD_CONFIG.limit).toBeGreaterThan(1);
    expect(ASSET_UPLOAD_CONFIG.retryDelays.length).toBeGreaterThan(0);
    // Backoff is non-decreasing (a retry storm cannot tighten the interval).
    const delays = ASSET_UPLOAD_CONFIG.retryDelays;
    for (let i = 1; i < delays.length; i++) {
      expect(delays[i]).toBeGreaterThanOrEqual(delays[i - 1]);
    }
  });

  it('large files still switch to multipart at the threshold', () => {
    fc.assert(
      fc.property(
        fc.integer({ min: ASSET_UPLOAD_CONFIG.multipartThreshold + 1, max: 2 ** 40 }),
        (size) => {
          expect(shouldUseMultipart(size)).toBe(true);
        }
      ),
      { numRuns: 100 }
    );
  });
});
