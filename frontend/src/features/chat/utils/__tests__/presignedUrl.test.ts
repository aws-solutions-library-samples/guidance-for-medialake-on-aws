/**
 * Deciding whether a presigned URL has lapsed, from the URL itself.
 *
 * Stored chat history always holds an expired link — a presigned URL lives ~15
 * minutes and the reference is what persists. The live stream and restored history
 * render through the same component, so there is no provenance flag to branch on;
 * the signature carries its own expiry, so it is asked directly.
 */
import { describe, it, expect, vi, afterEach } from 'vitest';

import { isPresignedUrlExpired } from '../presignedUrl';

const signed = (amzDate: string, expiresSeconds: number) =>
  `https://bucket.s3.amazonaws.com/key.png?X-Amz-Algorithm=AWS4-HMAC-SHA256&X-Amz-Date=${amzDate}&X-Amz-Expires=${expiresSeconds}&X-Amz-Signature=abc`;

afterEach(() => vi.useRealTimers());

function at(iso: string) {
  vi.useFakeTimers();
  vi.setSystemTime(new Date(iso));
}

describe('a signed url', () => {
  it('is live well inside its window', () => {
    at('2026-09-03T12:05:00Z');
    expect(isPresignedUrlExpired(signed('20260903T120000Z', 900))).toBe(false);
  });

  it('is expired past its window', () => {
    at('2026-09-03T12:20:00Z');
    expect(isPresignedUrlExpired(signed('20260903T120000Z', 900))).toBe(true);
  });

  it('is expired slightly early, by the skew', () => {
    // A url that lapses mid-render is refreshed rather than half-loaded.
    at('2026-09-03T12:14:45Z'); // 885s in, 900s window, 30s skew
    expect(isPresignedUrlExpired(signed('20260903T120000Z', 900))).toBe(true);
  });

  it('honours an explicit skew of zero', () => {
    at('2026-09-03T12:14:45Z');
    expect(isPresignedUrlExpired(signed('20260903T120000Z', 900), 0)).toBe(false);
  });
});

describe('when it cannot tell', () => {
  // A false negative shows a broken image, which the viewer already handles. A false
  // positive would discard a working url and refetch on every live render.
  it('treats an unsigned url as live', () => {
    expect(isPresignedUrlExpired('https://bucket.s3.amazonaws.com/key.png')).toBe(false);
  });

  it('treats a url missing the expiry as live', () => {
    expect(isPresignedUrlExpired('https://b.s3.amazonaws.com/k?X-Amz-Date=20260903T120000Z')).toBe(
      false
    );
  });

  it('treats a url missing the date as live', () => {
    expect(isPresignedUrlExpired('https://b.s3.amazonaws.com/k?X-Amz-Expires=900')).toBe(false);
  });

  it('tolerates a malformed date', () => {
    expect(isPresignedUrlExpired(signed('not-a-date', 900))).toBe(false);
  });

  it('tolerates something that is not a url', () => {
    expect(isPresignedUrlExpired('blob:1234')).toBe(false);
  });

  it('treats absent as live', () => {
    expect(isPresignedUrlExpired(undefined)).toBe(false);
  });
});
