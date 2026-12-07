/**
 * Per-entity-type identity hues — the one net-new color system in the entity
 * view feature (design-system spec → "Per-entity-type identity (Presentation Block)").
 *
 * Identity color is DATA, not a semantic UI token: each entity type carries an
 * `(icon, color)` pair in its Schema Service Presentation Block, and the view
 * system reads it — never writes it. The eight hues below are the shipped
 * platform defaults for the seeded types; a tenant Presentation Block may carry
 * anything. That is why they live here as an explicit seed table with a
 * documented open-slug contract, exactly like `lane-palettes.ts` does for
 * categorical lane color, rather than as `--color-primary` derivatives.
 *
 * **Mode-invariant by construction.** The hue IS the identity: the same episode
 * indigo renders on the page chip, the entity card and the graph node in every
 * theme and both color modes. The RAW hues are therefore declared once as CSS
 * vars in `index.css`'s `:root` block with NO `:root.light` counterpart, and
 * are deliberately NOT routed through `resolveToCSS` / `THEME_TOKEN_FIELDS`:
 * routing them would add nine pointless registry entries and demote
 * mode-invariance from a structural fact to a convention that a future edit
 * could quietly break. (If a later story needs tenant Presentation Block
 * overrides, those arrive as inline style values from data, not theme tokens.)
 *
 * The derived **ink** half is a different matter and IS theme-owned — see
 * `identityInk` below and `deriveIdentityInkTokens` in `theme-resolver.ts`,
 * which emits `--identity-{slug}-ink` per theme × mode × reduceEffects. That
 * mirrors the `--tier-*-raw` / `--tier-*-ink` precedent, where both halves ship
 * as CSS vars so a component never has to know the clamp exists.
 *
 * **Identity is never color-alone** (platform rule + WCAG, same posture as
 * `lane-palettes.ts`): the hue drives the icon, the ring and the background
 * tint ONLY. Label text always stays `text-text`, and every identified thing
 * renders icon + tint + text label. Two tenant types are allowed to collide on
 * the same hue — they are never auto-recolored, because the text label already
 * disambiguates them.
 *
 * The contrast obligations these values carry are gated, not asserted here:
 * `__tests__/contrast-audit.test.ts` runs the EMITTED `--identity-*-ink` vars
 * over the resolved surface tier for all 14 themes × 2 color modes × both
 * `reduceEffects` settings — i.e. it measures the shipped token, on the tier
 * that actually renders, rather than this module's return values.
 */

import { contrastRatio, hexToRgba, blendOver, ensureSurfaceContrast } from './theme-resolver';

// Seed hues

/**
 * The eight seeded entity-type identity hues, verbatim from the design-system spec
 * frontmatter `colors.identity-*` block (the frontmatter is the contract; the
 * hexes in the spine body are the reference render).
 *
 * Order is meaningful: it is the slot order `identityHueFor` hashes unknown
 * slugs into, so permuting it re-assigns every tenant-authored type's color.
 */
export const IDENTITY_SEED_HUES = {
  episode: '#818cf8',
  season: '#e879f9',
  series: '#c084fc',
  person: '#5eead4',
  location: '#6ee7b7',
  event: '#fda4af',
  topic: '#38bdf8',
  story: '#fb923c',
} as const;

/** A slug the platform seeds an identity hue for. */
export type SeededIdentitySlug = keyof typeof IDENTITY_SEED_HUES;

/**
 * The hue slots an unknown slug hashes into — the seeded eight, in order.
 */
export const IDENTITY_HUE_SLOTS: readonly string[] = Object.values(IDENTITY_SEED_HUES);

/** How many distinct slots the identity palette offers before it wraps. */
export const IDENTITY_PALETTE_SIZE = IDENTITY_HUE_SLOTS.length;

/**
 * The **asset** hue. Assets are a KIND, not an entity type: they are never
 * re-colored per type, so the entity/asset distinction survives in the graph
 * and in card grids (inherited from asset-detail's graph modal standard).
 * Kept out of `IDENTITY_SEED_HUES` on purpose — it must never be reachable
 * through `identityHueFor`, and it must never receive a Presentation Block.
 */
export const ASSET_KIND_HUE = '#60a5fa';

/**
 * `organization` shares the `person` teal by design (the ▣ / ⦿ glyphs
 * disambiguate), so it resolves through the alias map rather than owning a
 * ninth slot. Aliases are still identity data — a tenant Presentation Block
 * overrides them like any other type.
 */
const IDENTITY_SLUG_ALIASES: Readonly<Record<string, SeededIdentitySlug>> = {
  organization: 'person',
};

// CSS variables

/** CSS custom property name carrying a seeded slug's RAW identity hue. */
export function identityHueVar(slug: SeededIdentitySlug): string {
  return `--identity-${slug}`;
}

/**
 * CSS custom property carrying a seeded slug's derived INK — the clamped,
 * paintable value emitted per theme × mode by `deriveIdentityInkTokens`. This
 * is what `text-identity-*` / `ring-identity-*` resolve.
 */
export function identityInkVar(slug: SeededIdentitySlug): string {
  return `--identity-${slug}-ink`;
}

/** CSS custom property carrying the RAW asset KIND hue. */
export const ASSET_KIND_HUE_VAR = '--identity-asset';

/** CSS custom property carrying the derived asset KIND ink. */
export const ASSET_KIND_INK_VAR = '--identity-asset-ink';

// Open-slug resolution

/** FNV-1a over the slug — stable across runs, platforms and releases. */
function hashSlug(slug: string): number {
  let hash = 0x811c9dc5;
  for (let i = 0; i < slug.length; i++) {
    hash ^= slug.charCodeAt(i);
    hash = Math.imul(hash, 0x01000193) >>> 0;
  }
  return hash;
}

/**
 * The identity hue for an entity type slug.
 *
 * The slug space is **OPEN** — the same contract `getEntityGradientTokens`
 * documents for entity gradients. Only the eight types above are seeded by the
 * platform; every other slug is tenant-authored and arrives at runtime. So an
 * unknown slug hashes deterministically into one of the seeded slots rather
 * than hitting a closed switch or a throw: a tenant type gets a stable,
 * validated hue instead of an exception or a colorless fallback.
 *
 * Wrapping is the honest behavior for a cardinality no palette can bound — the
 * same reasoning as `laneColorAt`. A *generated* ninth hue would land wherever
 * it landed, unvalidated and quite possibly a near-duplicate of a neighbour;
 * repeating a known-good hue is the lesser failure, and the type's text label
 * is always rendered beside its icon, so color is never the only cue.
 */
export function identityHueFor(slug: string): string {
  const normalized = slug.trim().toLowerCase();
  const seeded = IDENTITY_SEED_HUES[normalized as SeededIdentitySlug];
  if (seeded) return seeded;

  const aliased = IDENTITY_SLUG_ALIASES[normalized];
  if (aliased) return IDENTITY_SEED_HUES[aliased];

  return IDENTITY_HUE_SLOTS[hashSlug(normalized) % IDENTITY_HUE_SLOTS.length];
}

/** Is this slug one the platform seeds (vs. hashed into a slot)? */
export function isSeededIdentitySlug(slug: string): boolean {
  return seededIdentitySlot(slug) !== null;
}

/**
 * The SEEDED slug a given slug resolves to, or `null` when it only hashes into
 * a slot.
 *
 * Exists because `isSeededIdentitySlug` alone is not enough to build a Tailwind
 * class name. `organization` is seeded — it aliases onto `person` — but there is
 * no `--identity-organization` var and therefore no `bg-identity-organization-raw`
 * utility, so `bg-identity-${slug}-raw` would silently produce no styling at
 * all. Callers that need a class name must resolve the SLOT first; callers that
 * only need a color can use {@link identityHueFor} directly.
 *
 * Kept here rather than re-derived by a consumer because the alias map is
 * private on purpose: one home for "which slugs the platform paints".
 */
export function seededIdentitySlot(slug: string): SeededIdentitySlug | null {
  const normalized = slug.trim().toLowerCase();
  if (normalized in IDENTITY_SEED_HUES) return normalized as SeededIdentitySlug;
  return IDENTITY_SLUG_ALIASES[normalized] ?? null;
}

// Rendered ink (raw hue → visible icon/ring color)

/** WCAG 1.4.11 non-text contrast — what an icon glyph and a ring must clear. */
export const IDENTITY_INK_MIN = 3;

/**
 * The RENDERED icon/ring color for an identity hue on a given backdrop.
 *
 * This is the raw/ink split the status tiers already use in `index.css` (see
 * the `--tier-*-raw` / `--tier-*-ink` comment there), applied to identity:
 *
 * - the **raw hue** is the identity and the contract — mode-invariant, one per
 *   type, the value a Presentation Block carries and `--identity-*` declares;
 * - the **ink** is what actually gets painted: lightness moved in OKLCH until
 *   it clears 3:1 against the surface behind it. Hue and chroma are held as
 *   steady as OKLab allows but are NOT preserved exactly — the per-channel sRGB
 *   gamut clamp costs some saturation on the way. Measured across all 14 themes
 *   × 2 modes × 2 reduceEffects settings × 9 hues: hue drift ≤ 5.2° (below the
 *   OKLCH just-noticeable difference, so the hue still reads as itself) and
 *   chroma loss up to 19.2% (worst case tokyo-night light, whose near-white
 *   surface forces the longest move). Restricted to the glass tier alone the
 *   envelope is ≤ 4.5° / 16.9%.
 *
 * The clamp is load-bearing rather than cosmetic: the nine seeds are authored
 * for the dark reference render, and 126 of the 252 hue × theme × mode combos
 * land between 1.10:1 and 2.98:1 against a light theme's surface tier — person
 * teal on tokyo-night light is 1.10:1, an invisible glyph. Painting the raw hue
 * there is the specific bug this function prevents. Clamping keeps episode
 * indigo and season fuchsia *recognisably* themselves while making them
 * visible; the alternative — the neutral-tier fallback — would strip per-type
 * identity from all eight types on all fourteen light themes at once, which is
 * not a fallback, it is deleting the feature.
 *
 * Callers do not normally invoke this directly: `resolveToCSS` emits the result
 * as `--identity-{slug}-ink` for every theme × mode × reduceEffects
 * combination, and `text-identity-*` / `ring-identity-*` resolve those vars.
 *
 * `backdropHex` must be the OPAQUE effective color behind the glyph (the
 * resolved surface tier already composited over the page background).
 */
export function identityInk(hue: string, backdropHex: string): string {
  return ensureSurfaceContrast(hue, backdropHex, IDENTITY_INK_MIN);
}

/** `identityInk` for an entity type slug (open slug space — see above). */
export function identityInkFor(slug: string, backdropHex: string): string {
  return identityInk(identityHueFor(slug), backdropHex);
}

// Tints

/**
 * Graph node fill alphas, pinned for EVERY type by the spine's identity table
 * (focus .28 / neighbor .16) so node emphasis reads as depth-in-the-graph
 * rather than as a per-type difference.
 */
export const IDENTITY_NODE_FILL_FOCUS_ALPHA = 0.28;
export const IDENTITY_NODE_FILL_NEIGHBOR_ALPHA = 0.16;

/** WCAG AA for normal text — the floor `identityTintOrFallback` enforces. */
export const IDENTITY_TINT_TEXT_MIN = 4.5;

/** An `rgba()` tint of a slug's identity hue at `alpha`. */
export function identityTint(slug: string, alpha: number): string {
  return hexToRgba(identityHueFor(slug), alpha);
}

/**
 * The 4.5:1 auto-fallback, as code rather than prose.
 *
 * The spine rule: identity drives icon/ring/tint only, and "any identity tint
 * that would put text below 4.5:1 falls back automatically to the neutral tier
 * (tint dropped, icon + label retained)". Returning `null` IS that fallback:
 * the caller renders the neutral surface with no tint, keeping the icon and the
 * label, so the type stays identified without an unreadable chip.
 *
 * `backdropHex` must be the OPAQUE effective color behind the tint (the
 * resolved surface tier already composited over the page background) —
 * `contrastRatio` cannot reason about translucency.
 *
 * **This function has no production call site, and the shipped chip does not use
 * it.** `identitySurface` / `EntityTypeChip` paint `identityTint` unconditionally,
 * because a component inside a glass surface has no resolved OPAQUE text or
 * backdrop to pass here. The AA guarantee for what actually renders therefore
 * comes from the UNCONDITIONAL row in `__tests__/contrast-audit.test.ts` ("…clears
 * AA with no fallback escape"), which measures `identityTint` directly. This
 * function stays as the executable form of that rule for a future caller that *can*
 * supply resolved colours — the disjunctive gate row beside the unconditional one
 * is named for exactly that caller, and is not what protects the chip.
 *
 * The margin is thin, not comfortable: across 14 themes × 2 modes × 2
 * `reduceEffects` × 8 hues × both alphas the worst measured ratio is **4.700:1**
 * (nord dark, person teal, reduceEffects=true, α=.28) — 0.200 above the floor, and
 * no combination engages the fallback. A palette edit that lightens a dark theme's
 * text a few percent will now break the unconditional gate, which is the point of
 * its being unconditional. Restore the margin; do not relax the row.
 */
export function identityTintOrFallback(
  slug: string,
  alpha: number,
  textHex: string,
  backdropHex: string
): string | null {
  const composited = blendOver(identityHueFor(slug), backdropHex, alpha);
  if (contrastRatio(textHex, composited) < IDENTITY_TINT_TEXT_MIN) return null;
  return identityTint(slug, alpha);
}
