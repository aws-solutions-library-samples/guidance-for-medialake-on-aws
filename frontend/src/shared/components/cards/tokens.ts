/**
 * Card System — Semantic Token Constants & Helpers
 *
 * Defines card-specific and entity-specific CSS custom property names
 * and helper functions for referencing them. Components use these
 * constants instead of hardcoding CSS variable strings.
 */

import type { AspectRatio } from './types';

// Aspect

/**
 * The CSS `aspect-ratio` each {@link AspectRatio} paints.
 *
 * Lives here, in a module with no components, so BOTH the card that paints the box
 * (`CardMedia`) and anything that must paint the SAME box without one can read it.
 * `features/entities`' loading skeleton is the second reader: it stands in for the grid, so it
 * renders outside any `CardConfigProvider` and takes the value from the preferences store —
 * and if it carried its own copy of this map the two would drift, which shows up as a flash of
 * the wrong shape the instant data lands. That is the exact failure a skeleton exists to
 * prevent, and it is how the skeleton came to be stuck at 16:9 while the card had moved to
 * square.
 *
 * `grid/constants.ts` holds the NUMERIC form of the same fact (`ASPECT_RATIO_VALUES`) for
 * row-height arithmetic. Two representations, one meaning — change both together.
 */
export const ASPECT_RATIO_CSS: Record<AspectRatio, string> = {
  portrait: '3 / 4',
  square: '1 / 1',
  landscape: '16 / 9',
};

// Card Tokens

/** Card-specific CSS custom property names */
export const CARD_TOKENS = {
  mediaBackground: '--card-media-background',
  mediaPlaceholder: '--card-media-placeholder',
  mediaIcon: '--card-media-icon',
  badgeBackground: '--card-badge-background',
  badgeText: '--card-badge-text',
  selectedRing: '--card-selected-ring',
  // Existing card tokens (defined in ThemeContext already)
  background: '--card-background',
  border: '--card-border',
  hoverBackground: '--card-hover-background',
  hoverBorder: '--card-hover-border',
  footerBackground: '--card-footer-background',
  footerBorder: '--card-footer-border',
} as const;

// Entity Gradient Tokens

/** Entity-type gradient CSS custom property names */
export const ENTITY_TOKENS = {
  personGradientFrom: '--entity-person-gradient-from',
  personGradientTo: '--entity-person-gradient-to',
  orgGradientFrom: '--entity-org-gradient-from',
  orgGradientTo: '--entity-org-gradient-to',
  locationGradientFrom: '--entity-location-gradient-from',
  locationGradientTo: '--entity-location-gradient-to',
  interviewGradientFrom: '--entity-interview-gradient-from',
  interviewGradientTo: '--entity-interview-gradient-to',
  defaultGradientFrom: '--entity-default-gradient-from',
  defaultGradientTo: '--entity-default-gradient-to',
} as const;

// Helpers

/** Returns a CSS `var()` reference for a given token name */
export function tokenVar(token: string): string {
  return `var(${token})`;
}

/**
 * Returns the entity gradient token pair (from/to) for a given entity type ID.
 * Falls back to default gradient for unknown types.
 *
 * Like the header registry, this is an opportunistic map over an OPEN slug
 * space. Only `person` and `location` are seeded by the platform; `organization`
 * and `interview` arrive by importing a template. The `default` arm is the
 * contract — every unrecognised slug, including every tenant-authored type, gets
 * a valid gradient — so cases here are decoration for the types we happen to
 * know, not an enumeration of what may exist.
 */
export function getEntityGradientTokens(entityTypeId: string): {
  from: string;
  to: string;
} {
  switch (entityTypeId) {
    case 'person':
      return {
        from: ENTITY_TOKENS.personGradientFrom,
        to: ENTITY_TOKENS.personGradientTo,
      };
    case 'organization':
      return {
        from: ENTITY_TOKENS.orgGradientFrom,
        to: ENTITY_TOKENS.orgGradientTo,
      };
    case 'location':
      return {
        from: ENTITY_TOKENS.locationGradientFrom,
        to: ENTITY_TOKENS.locationGradientTo,
      };
    case 'interview':
      return {
        from: ENTITY_TOKENS.interviewGradientFrom,
        to: ENTITY_TOKENS.interviewGradientTo,
      };
    default:
      return {
        from: ENTITY_TOKENS.defaultGradientFrom,
        to: ENTITY_TOKENS.defaultGradientTo,
      };
  }
}
