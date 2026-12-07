/**
 * Shared visual language for collection cards.
 *
 * Extracted so the full card and the widget card cannot drift. They did: the full
 * card was redesigned and the widget card was left behind, which meant the Home
 * page still showed the old treatment — solid slabs and "0 assets" pills — while
 * the collections page showed the new one. Same object, two appearances, on two
 * screens a user moves between constantly.
 */

/**
 * Background for a band with no cover image.
 *
 * The shared placeholder token is a solid mid-tone. That is right on an asset card,
 * where a missing thumbnail is the exception, and wrong for collections, where MOST
 * have no cover: a grid of solid slabs shouts louder than the names, which are the
 * thing being read. So the token is mixed down until the band recedes.
 *
 * An accent colour, when set, takes precedence — without covers it is the only
 * thing that makes a wall of folders scannable.
 *
 * `color-mix` keeps this theme-safe: the token still resolves per theme rather than
 * being replaced by a hardcoded colour that would break every custom theme.
 */
export function bandBackground(color: string | undefined): string {
  // 8-digit hex keeps an accent a pure style value — no colour library, no parsing.
  if (color && /^#[0-9a-f]{6}$/i.test(color)) return `${color}24`;
  if (color) return color;
  return 'color-mix(in srgb, var(--card-media-placeholder) 45%, transparent)';
}

/** A collection is rule-populated, so it cannot be curated by hand. */
export function isSmartCollection(membershipType: string | undefined): boolean {
  return membershipType === 'dynamic' || membershipType === 'hybrid';
}

/** Shared classes for the small status/count chips overlaid on a cover band. */
export const CHIP_CLASS = 'rounded bg-[var(--card-badge-background)] text-[var(--card-badge-text)]';
