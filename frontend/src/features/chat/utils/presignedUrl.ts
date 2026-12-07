/**
 * Has a presigned S3 URL expired?
 *
 * A generated artifact's URL is minted per read and lives ~15 minutes. Stored chat
 * history therefore always holds a URL that is expired by the time anyone reloads
 * the session — the reference (`jobId`, `s3Key`) is what persists, not the link.
 *
 * Deciding from the URL rather than from where the payload came from is deliberate:
 * the live stream and restored history flow through the same renderer, so there is no
 * reliable provenance flag to branch on, and adding one would mean every caller has
 * to remember to set it. The signature carries its own expiry, so ask it.
 */

/** SigV4 query parameters that carry the signing time and lifetime. */
const SIGNED_AT = 'X-Amz-Date';
const LIFETIME_SECONDS = 'X-Amz-Expires';

/**
 * Parse `X-Amz-Date` (`YYYYMMDDTHHMMSSZ`) to epoch milliseconds.
 *
 * Hand-parsed because that basic ISO-8601 form has no separators and `Date.parse`
 * does not accept it consistently across engines.
 */
function parseAmzDate(value: string): number | null {
  const m = /^(\d{4})(\d{2})(\d{2})T(\d{2})(\d{2})(\d{2})Z$/.exec(value);
  if (!m) return null;
  const [, y, mo, d, h, mi, s] = m;
  return Date.UTC(+y, +mo - 1, +d, +h, +mi, +s);
}

/**
 * True when the URL is a presigned link whose signature has lapsed.
 *
 * Returns **false when it cannot tell** — an unsigned URL, or one missing either
 * parameter. A false negative shows a broken image, which the viewer already handles;
 * a false positive would discard a working URL and force a needless refetch on every
 * live render.
 *
 * @param skewSeconds Treat a URL as expired this many seconds early, so one that
 *   lapses mid-render is refreshed rather than half-loaded.
 */
export function isPresignedUrlExpired(url: string | undefined, skewSeconds = 30): boolean {
  if (!url) return false;
  let params: URLSearchParams;
  try {
    params = new URL(url).searchParams;
  } catch {
    return false; // Not a URL we can reason about.
  }
  const signedAt = params.get(SIGNED_AT);
  const lifetime = params.get(LIFETIME_SECONDS);
  if (!signedAt || !lifetime) return false;

  const start = parseAmzDate(signedAt);
  const seconds = Number(lifetime);
  if (start === null || !Number.isFinite(seconds)) return false;

  return Date.now() >= start + (seconds - skewSeconds) * 1000;
}
