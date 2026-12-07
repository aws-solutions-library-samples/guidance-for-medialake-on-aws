/**
 * Client-side shape check for model policy patterns.
 *
 * Mirrors what the backend's `globMatch` accepts: a provider segment, a slash,
 * and a non-empty model pattern (with `*` wildcards). Not a full validation —
 * the backend owns that — just enough to refuse the two obvious typos (no
 * slash, empty half) before a round trip.
 */

const PATTERN_RE = /^[a-z0-9_-]+\/\S+$/i;

export function isValidModelPattern(value: string): boolean {
  return PATTERN_RE.test(value.trim());
}
