/**
 * "Same media, or different media?" for presigned playback URLs.
 *
 * The signature lives in the query, so a routine refetch of one asset returns a URL
 * differing only there. String comparison cannot tell that from a different asset, and
 * the two need opposite handling: preserve the position, or start at zero.
 *
 * Identity is origin + pathname — what CloudFront maps to an object.
 */

/**
 * Falls back to the raw string when unparseable, not `''`: a raw value still equals
 * itself and never equals a different one, whereas every empty value would look like
 * the same media as every other.
 */
export function playbackIdentity(url: string | null | undefined): string {
  const raw = (url ?? '').trim();
  if (!raw) return '';
  try {
    // Relative URLs are legitimate (`/media/...`); the base is never read back, and is
    // the same placeholder every time, so two relative paths compare on their paths.
    const parsed = new URL(raw, 'https://playback.invalid');
    return `${parsed.origin}${parsed.pathname}`;
  } catch {
    return raw;
  }
}

/** Empty is never the same as anything, including another empty. */
export function isSameMedia(a: string | null | undefined, b: string | null | undefined): boolean {
  const left = playbackIdentity(a);
  return left !== '' && left === playbackIdentity(b);
}
