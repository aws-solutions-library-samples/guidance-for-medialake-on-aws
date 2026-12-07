/** Narrowest row-label gutter; enough for most domain names at 11px. */
const LABEL_GUTTER = 96;

/** Widest the gutter grows, so a long label cannot squeeze the plot away. */
const MAX_LABEL_GUTTER = 168;

/** Approximate advance of one 11px character, for sizing the gutter without layout. */
const LABEL_CHAR_WIDTH = 6.4;

/**
 * The gutter for these rows: wide enough for the longest label (plus the 8px gap
 * before the plot), never narrower than LABEL_GUTTER nor wider than
 * MAX_LABEL_GUTTER. A fixed 96px clipped "Platform operations".
 */
export function labelGutterFor(labels: readonly string[]): number {
  const longest = labels.reduce((max, label) => Math.max(max, label.length), 0);
  const needed = Math.ceil(longest * LABEL_CHAR_WIDTH) + 12;
  return Math.min(MAX_LABEL_GUTTER, Math.max(LABEL_GUTTER, needed));
}
