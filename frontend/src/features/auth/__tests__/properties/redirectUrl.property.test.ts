/**
 * Property-Based Tests for Redirect URL Utilities
 *
 * Tests that redirect URL validation and sanitization correctly
 * prevents open redirect vulnerabilities while allowing valid internal URLs.
 *
 * Redirect URL Preservation
 * Invalid Redirect URL Sanitization
 */

import { describe, it, expect } from 'vitest';
import * as fc from 'fast-check';
import { isValidRedirectUrl, getRedirectUrl, createLoginUrl } from '../../utils/redirectUrl';

// Test Generators (Arbitraries)

/**
 * Arbitrary for generating valid internal path segments
 */
const pathSegmentArbitrary: fc.Arbitrary<string> = fc
  .string({ minLength: 1, maxLength: 20 })
  .filter((s) => /^[a-z0-9_-]+$/.test(s))
  .map((s) => s.toLowerCase().replace(/[^a-z0-9_-]/g, 'x') || 'x');

/**
 * Arbitrary for generating valid internal URLs (relative paths)
 */
const validInternalUrlArbitrary: fc.Arbitrary<string> = fc
  .array(pathSegmentArbitrary, { minLength: 1, maxLength: 4 })
  .map((segments) => '/' + segments.join('/'));

/**
 * Arbitrary for generating valid internal URLs with query params
 */
const validInternalUrlWithQueryArbitrary: fc.Arbitrary<string> = fc
  .tuple(
    validInternalUrlArbitrary,
    fc.array(fc.tuple(pathSegmentArbitrary, pathSegmentArbitrary), { minLength: 0, maxLength: 3 })
  )
  .map(([path, params]) => {
    if (params.length === 0) return path;
    const queryString = params.map(([k, v]) => `${k}=${v}`).join('&');
    return `${path}?${queryString}`;
  });

/**
 * Arbitrary for generating external URLs (different origins)
 */
const externalUrlArbitrary: fc.Arbitrary<string> = fc.oneof(
  // Absolute URLs with protocol
  fc
    .tuple(fc.constantFrom('http', 'https'), fc.domain(), validInternalUrlArbitrary)
    .map(([protocol, domain, path]) => `${protocol}://${domain}${path}`),
  // Protocol-relative URLs
  fc.tuple(fc.domain(), validInternalUrlArbitrary).map(([domain, path]) => `//${domain}${path}`)
);

/**
 * Arbitrary for generating dangerous URLs (XSS attempts)
 */
const dangerousUrlArbitrary: fc.Arbitrary<string> = fc.constantFrom(
  'javascript:alert(1)',
  'javascript:void(0)',
  'data:text/html,<script>alert(1)</script>',
  'vbscript:msgbox(1)',
  '/path?redirect=javascript:alert(1)',
  '/%2f%2fevil.com',
  '/\\evil.com'
);

/**
 * Arbitrary for generating invalid URLs
 */
const invalidUrlArbitrary: fc.Arbitrary<string> = fc.oneof(
  externalUrlArbitrary,
  dangerousUrlArbitrary,
  fc.constant(''),
  fc.constant('   '),
  fc.constant('/login'),
  fc.constant('/login?foo=bar')
);

// Property Tests

describe('Redirect URL Properties', () => {
  /**
   * Invalid Redirect URL Sanitization
   *
   * For any redirect parameter containing an external URL (different origin)
   * or invalid path, the system SHALL redirect to the default home route instead.
   */
  describe('Invalid Redirect URL Sanitization', () => {
    it('external URLs are rejected', () => {
      fc.assert(
        fc.property(externalUrlArbitrary, (url) => {
          expect(isValidRedirectUrl(url)).toBe(false);
        }),
        { numRuns: 100 }
      );
    });

    it('dangerous URLs are rejected', () => {
      fc.assert(
        fc.property(dangerousUrlArbitrary, (url) => {
          expect(isValidRedirectUrl(url)).toBe(false);
        }),
        { numRuns: 100 }
      );
    });

    it('getRedirectUrl returns fallback for invalid URLs', () => {
      fc.assert(
        fc.property(invalidUrlArbitrary, (invalidUrl) => {
          const params = new URLSearchParams();
          params.set('redirect', invalidUrl);

          const result = getRedirectUrl(params);
          expect(result).toBe('/');
        }),
        { numRuns: 100 }
      );
    });

    it('getRedirectUrl returns custom fallback for invalid URLs', () => {
      fc.assert(
        fc.property(invalidUrlArbitrary, validInternalUrlArbitrary, (invalidUrl, fallback) => {
          const params = new URLSearchParams();
          params.set('redirect', invalidUrl);

          const result = getRedirectUrl(params, fallback);
          expect(result).toBe(fallback);
        }),
        { numRuns: 100 }
      );
    });

    it('createLoginUrl excludes invalid redirect URLs', () => {
      fc.assert(
        fc.property(invalidUrlArbitrary, (invalidUrl) => {
          const loginUrl = createLoginUrl(invalidUrl);
          // Should return plain login path without redirect param
          expect(loginUrl).toBe('/login');
        }),
        { numRuns: 100 }
      );
    });
  });

  /**
   * Redirect URL Preservation
   *
   * For any valid internal URL that triggers an auth redirect, the login page URL
   * SHALL contain a redirect parameter with the original URL encoded.
   */
  describe('Redirect URL Preservation', () => {
    it('valid internal URLs are accepted', () => {
      fc.assert(
        fc.property(validInternalUrlArbitrary, (url) => {
          expect(isValidRedirectUrl(url)).toBe(true);
        }),
        { numRuns: 100 }
      );
    });

    it('valid internal URLs with query params are accepted', () => {
      fc.assert(
        fc.property(validInternalUrlWithQueryArbitrary, (url) => {
          expect(isValidRedirectUrl(url)).toBe(true);
        }),
        { numRuns: 100 }
      );
    });

    it('getRedirectUrl preserves valid URLs', () => {
      fc.assert(
        fc.property(validInternalUrlArbitrary, (validUrl) => {
          const params = new URLSearchParams();
          params.set('redirect', validUrl);

          const result = getRedirectUrl(params);
          expect(result).toBe(validUrl);
        }),
        { numRuns: 100 }
      );
    });

    it('createLoginUrl includes valid redirect URLs', () => {
      fc.assert(
        fc.property(validInternalUrlArbitrary, (validUrl) => {
          const loginUrl = createLoginUrl(validUrl);

          // Should contain the redirect parameter
          expect(loginUrl).toContain('/login?redirect=');

          // Extract and decode the redirect param
          const url = new URL(loginUrl, 'http://localhost');
          const redirectParam = url.searchParams.get('redirect');

          expect(redirectParam).toBe(validUrl);
        }),
        { numRuns: 100 }
      );
    });

    it('redirect URL round-trip preserves the original URL', () => {
      fc.assert(
        fc.property(validInternalUrlArbitrary, (originalUrl) => {
          // Create login URL with redirect
          const loginUrl = createLoginUrl(originalUrl);

          // Extract search params from login URL
          const url = new URL(loginUrl, 'http://localhost');

          // Get redirect URL back
          const recoveredUrl = getRedirectUrl(url.searchParams);

          expect(recoveredUrl).toBe(originalUrl);
        }),
        { numRuns: 100 }
      );
    });
  });

  /**
   * Additional edge case tests
   */
  describe('Edge Cases', () => {
    it('empty redirect param returns fallback', () => {
      const params = new URLSearchParams();
      expect(getRedirectUrl(params)).toBe('/');
    });

    it('missing redirect param returns fallback', () => {
      const params = new URLSearchParams('foo=bar');
      expect(getRedirectUrl(params)).toBe('/');
    });

    it('works with plain object search params', () => {
      fc.assert(
        fc.property(validInternalUrlArbitrary, (validUrl) => {
          const params = { redirect: validUrl };
          const result = getRedirectUrl(params);
          expect(result).toBe(validUrl);
        }),
        { numRuns: 100 }
      );
    });

    it('createLoginUrl with undefined returns plain login path', () => {
      expect(createLoginUrl(undefined)).toBe('/login');
    });

    it('createLoginUrl with empty string returns plain login path', () => {
      expect(createLoginUrl('')).toBe('/login');
    });
  });
});
