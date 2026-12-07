/**
 * Per-entity-type identity, expressed as the exact classes and inline styles a
 * component may apply — the raw/ink discipline in one place so it cannot be
 * re-derived (and re-derived wrongly) per call site.
 *
 * ## The rule, and why it is not one line
 *
 * `tailwind.config.ts` publishes an identity raw/ink PAIR:
 * `identity-{slug}` resolves the theme-derived **ink** (clamped to 3:1 non-text
 * against the resolved surface tier) and `identity-{slug}-raw` the
 * mode-invariant **seed hue**. The discipline is *raw for tints and fills, ink
 * for glyphs and rings*, and it is load-bearing: all eight seeds measure
 * 1.10–2.98:1 against a light theme's surface tier, so a raw hue painted as a
 * glyph is an invisible glyph.
 *
 * Three things make this a module rather than a template string:
 *
 * 1. **Tailwind cannot see a computed class name.** There is no `safelist` in
 *    this repo's Tailwind 4 setup, so `bg-identity-${slug}-raw/28` is never
 *    generated. The class strings below are LITERALS for exactly that reason —
 *    do not "simplify" them into interpolation.
 * 2. **A seeded slug is not always a paintable slug.** `organization` is seeded
 *    (`isSeededIdentitySlug` is true) but aliases onto `person`'s hue and has no
 *    `--identity-organization` var, so it has no utilities either.
 *    {@link seededIdentitySlot} resolves the SLOT; these tables are keyed by it.
 * 3. **The open slug space has no ink at all.** A tenant-authored slug hashes
 *    into one of the eight hues, but no CSS var and therefore no `-ink` utility
 *    exists for it. Its tint is applied as an inline `rgba()` from
 *    `identityTint` — the case `eslint.config.js`'s raw-color rule explicitly
 *    documents ("identity color is a runtime string applied as an inline style
 *    value") — while its glyph and ring stay on SEMANTIC tokens. Painting an
 *    unclamped hue as a glyph is the one thing no branch here does.
 *
 * `.ts`, not `.tsx`: a module exporting non-components trips
 * `react-refresh/only-export-components` once per export.
 */

import { clsx } from 'clsx';
import type { CSSProperties } from 'react';
import {
  identityInkVar,
  identityTint,
  seededIdentitySlot,
  type SeededIdentitySlug,
} from '@/config/identity-hues';

/**
 * The tint alpha every identity surface uses, pinned by the design-system spec's
 * identity table (the same .28 the graph's focus node fill uses) and the alpha
 * `config/__tests__/contrast-audit.test.ts` measures all eight hues at.
 */
export const IDENTITY_TINT_ALPHA = 0.28;

/**
 * `bg-identity-{slug}-raw/28` per seeded slot. RAW, because a tint is a wash
 * behind text and the text carries the meaning.
 */
const IDENTITY_TINT_CLASS: Record<SeededIdentitySlug, string> = {
  episode: 'bg-identity-episode-raw/28',
  season: 'bg-identity-season-raw/28',
  series: 'bg-identity-series-raw/28',
  person: 'bg-identity-person-raw/28',
  location: 'bg-identity-location-raw/28',
  event: 'bg-identity-event-raw/28',
  topic: 'bg-identity-topic-raw/28',
  story: 'bg-identity-story-raw/28',
};

/** `text-identity-{slug}` per seeded slot. INK — this is a glyph. */
const IDENTITY_GLYPH_CLASS: Record<SeededIdentitySlug, string> = {
  episode: 'text-identity-episode',
  season: 'text-identity-season',
  series: 'text-identity-series',
  person: 'text-identity-person',
  location: 'text-identity-location',
  event: 'text-identity-event',
  topic: 'text-identity-topic',
  story: 'text-identity-story',
};

/** `ring-identity-{slug}` per seeded slot. INK — a ring is a border. */
const IDENTITY_RING_CLASS: Record<SeededIdentitySlug, string> = {
  episode: 'ring-identity-episode',
  season: 'ring-identity-season',
  series: 'ring-identity-series',
  person: 'ring-identity-person',
  location: 'ring-identity-location',
  event: 'ring-identity-event',
  topic: 'ring-identity-topic',
  story: 'ring-identity-story',
};

/**
 * The glyph/ring tokens an UNSEEDED slug gets. Semantic, deliberately: there is
 * no clamped ink for a hue that exists only at runtime, and the raw hue is the
 * value the clamp exists to avoid painting.
 */
const UNSEEDED_GLYPH_CLASS = 'text-text-secondary';
const UNSEEDED_RING_CLASS = 'ring-[var(--surface-border)]';

/** What a component applies to render one type's identity surface. */
export interface IdentitySurface {
  /** The seeded slot this slug paints through, or `null` for a hashed slug. */
  slot: SeededIdentitySlug | null;
  /** Tailwind classes for the tint + glyph + ring. Always safe to apply. */
  className: string;
  /**
   * Inline tint for an unseeded slug, `undefined` for a seeded one.
   *
   * An inline style rather than a class because the hue is DATA that arrives at
   * runtime; there is no build-time class for it and there cannot be.
   */
  style: CSSProperties | undefined;
}

/**
 * The classes + inline style for one entity type's identity surface.
 *
 * Seeded slot → all three halves come from the token pair. Unseeded slug → the
 * tint is an inline `rgba()` of the hashed hue and the glyph/ring stay semantic.
 */
export function identitySurface(slug: string): IdentitySurface {
  const slot = seededIdentitySlot(slug);
  if (slot !== null) {
    return {
      slot,
      className: clsx(
        IDENTITY_TINT_CLASS[slot],
        IDENTITY_GLYPH_CLASS[slot],
        IDENTITY_RING_CLASS[slot]
      ),
      style: undefined,
    };
  }
  return {
    slot: null,
    className: clsx(UNSEEDED_GLYPH_CLASS, UNSEEDED_RING_CLASS),
    style: { backgroundColor: identityTint(slug, IDENTITY_TINT_ALPHA) },
  };
}

/**
 * A gradient pair for the monogram fallback, as inline style values.
 *
 * Deliberately NOT `getEntityGradientTokens` (`shared/components/cards/tokens.ts`):
 * that helper is a closed four-case switch over `person` / `organization` /
 * `location` / `interview` whose `default` arm sends every other slug —
 * including every seeded identity type and every tenant type — to ONE shared
 * neutral gradient. Reusing it would make the monogram type-blind for the very
 * types this feature identifies. This derives from the same hue
 * `identityHueFor` gives the chip, so the monogram and the chip agree by
 * construction.
 *
 * Both stops are the identity hue at different alphas, so the gradient is a
 * tint of a gated hue rather than a second colour decision. The initials
 * themselves render on `text-text`, never on the hue.
 */
export function identityGradientStyle(slug: string): CSSProperties {
  return {
    backgroundImage: `linear-gradient(140deg, ${identityTint(slug, 0.34)}, ${identityTint(slug, 0.1)})`,
  };
}

/** SVG paint values for one graph node's circle. */
export interface IdentityGraphNode {
  /** `fill` — a tint, so RAW (the hue behind a label that carries the meaning). */
  fill: string;
  /** `stroke` — a ring, so INK for a seeded slot, semantic for a hashed slug. */
  stroke: string;
  /** `strokeWidth` — the design system's focus 2.6 / neighbour 1.6. */
  strokeWidth: number;
  /** the design system's focus r34 / neighbour r25. */
  radius: number;
}

/**
 * The SVG paint for one graph node — the fourth consumer of this module, and the
 * one its header docstring has been anticipating from the start ("…and (later)
 * relationship rows and graph nodes").
 *
 * It lives here rather than in the graph feature for the reason the whole module
 * exists: a node painted from its own colour derivation would be free to
 * disagree with the header chip and the breadcrumb crumb for the same type.
 *
 * **Inline values, not classes, and that is not a shortcut.** Tailwind 4 with no
 * safelist cannot generate `fill-identity-${slug}-raw/28`, and SVG `fill` /
 * `stroke` take paint values directly — so the seeded branch resolves the token
 * through `var()` (the clamped ink the contrast gate measures) and the tint is an
 * `rgba()` of the raw hue, which is exactly the raw-for-fills / ink-for-rings
 * discipline the rest of this file follows.
 *
 * The alphas are the design system's pinned pair: **focus .28** (the same
 * {@link IDENTITY_TINT_ALPHA} every other identity surface uses, so the focus
 * node and the page's own chip are the same wash) and **neighbour .16**.
 */
export function identityGraphNode(slug: string, isFocus: boolean): IdentityGraphNode {
  const slot = seededIdentitySlot(slug);
  return {
    fill: identityTint(slug, isFocus ? IDENTITY_TINT_ALPHA : GRAPH_NEIGHBOUR_TINT_ALPHA),
    // An unseeded slug has no clamped ink, and painting its raw hue as a ring is
    // the one thing no branch in this module does — so it falls back to the
    // semantic border, same as `identitySurface`.
    stroke: slot === null ? 'var(--surface-border)' : `var(${identityInkVar(slot)})`,
    strokeWidth: isFocus ? 2.6 : 1.6,
    radius: isFocus ? GRAPH_FOCUS_RADIUS : GRAPH_NEIGHBOUR_RADIUS,
  };
}

/** DESIGN: neighbour fill tint alpha, paired with {@link IDENTITY_TINT_ALPHA}. */
export const GRAPH_NEIGHBOUR_TINT_ALPHA = 0.16;

/** DESIGN: focus node radius. */
export const GRAPH_FOCUS_RADIUS = 34;

/** DESIGN: neighbour node radius. */
export const GRAPH_NEIGHBOUR_RADIUS = 25;
