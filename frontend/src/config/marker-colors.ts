/**
 * The ONE marker-colour mapper: (token, hue, override) + palette → colour.
 *
 * Every surface that paints a marker or a lane resolves through here — the
 * canvas marker bars and the Segment Metadata tab alike. That is the point: the
 * two used to derive colour independently (`lane.record?.color || laneColor(ns)`
 * duplicated in two components), which is how they were free to disagree.
 *
 * Returns a CONCRETE colour string, never a CSS `var()`. Omakase draws marker
 * bars on Konva, which cannot read a custom property, so a var would have to be
 * resolved back to a colour before it could be used — and having two output
 * shapes for one concept is the fragmentation this refactor exists to remove.
 * DOM consumers resolve against the palette on the theme in context, so a theme
 * switch repaints them through the normal React path.
 */

import { logger } from '@/utils/logger';
import {
  FALLBACK_MARKER_TOKEN,
  isMarkerColorToken,
  type MarkerColorToken,
  type MarkerTokenPalette,
} from './marker-tokens';

/**
 * The colour instruction carried by a marker bar or a marker.
 *
 * Deliberately loose about `colorToken`: it arrives from the server, which may
 * legitimately be ahead of this client, so it is typed as the wire's `string`
 * and narrowed here rather than asserted at the boundary.
 */
export interface MarkerColorSpec {
  /** The semantic token. An unrecognised value degrades to `neutral`. */
  readonly colorToken?: string | null;
  /** Which hue within the token — an instance, level or severity. Wraps. */
  readonly colorHue?: number | null;
  /** An explicit colour that bypasses the token entirely. */
  readonly colorOverride?: string | null;
}

/**
 * Unknown tokens already warned about.
 *
 * Warning per CALL would emit thousands of identical lines for one bad
 * namespace on a transcript lane — a log flood is its own incident. Keyed by
 * token so a second, different unknown token still surfaces.
 */
const warnedTokens = new Set<string>();

/** Unpaintable colour overrides already warned about. Same rationale. */
const warnedOverrides = new Set<string>();

/**
 * Cap on distinct unknown tokens remembered.
 *
 * The legitimate ceiling is the server's vocabulary (order 10s). A cap exists
 * because a malfunctioning writer could emit a unique token per marker, and an
 * unbounded Set in a long-lived tab is a leak — which is precisely the class of
 * bug this whole effort is about.
 */
const MAX_WARNED_TOKENS = 50;

/** Reset the warn-once memos. Test seam only. */
export function resetMarkerColorWarnings(): void {
  warnedTokens.clear();
  warnedOverrides.clear();
}

/**
 * Hex, or a CSS colour function — the forms a style attribute will definitely
 * accept, used when `CSS.supports` is unavailable (jsdom, SSR).
 */
const CSS_COLOR_SYNTAX =
  /^(#(?:[0-9a-f]{3,4}|[0-9a-f]{6}|[0-9a-f]{8})|(?:rgba?|hsla?|hwb|lab|lch|oklab|oklch|color|color-mix)\([^;{}]*\))$/i;

/**
 * Can this string actually be painted?
 *
 * This exists because of a real defect, not as defensive habit. The bars
 * projection used to map a namespace record's `color` field — half of its
 * `(icon, color)` BADGING pair, written by the seeder as `"sky"`, `"violet"`,
 * `"amber"` — onto `colorOverride`. Those are design-palette names, not CSS
 * colours, and `colorOverride` hands its value straight to a style attribute
 * (and to the player's `markerColor`), so they resolved to
 * `background-color: sky` and painted NOTHING. Nothing reported it either: the
 * lane's markers went invisible while every count and label stayed correct.
 *
 * The SOURCE is fixed — `resolve_color_override` in `marker_bars.py` now reads a
 * dedicated field and documents why the badging pair can never be it. This check
 * stays because it guards a different question: an override is operator- or
 * tenant-authored free text, and an older deployed service still sends the old
 * mapping. Degrading to the token keeps such a lane visible and merely
 * mis-hued, which is recoverable, instead of invisible, which is not.
 *
 * `CSS.supports` is the authority where it exists: it accepts every named colour
 * (`teal`) and every modern function, and rejects `sky`, which is exactly the
 * discrimination needed. The regex is the fallback for non-browser environments,
 * and is deliberately narrower — a named colour there degrades to the token,
 * which is a visible lane rather than an invisible one.
 */
function isPaintableColor(value: string): boolean {
  const supports = globalThis.CSS?.supports;
  if (typeof supports === 'function') {
    try {
      return globalThis.CSS.supports('color', value);
    } catch {
      // A malformed value can throw in some engines; fall through to the syntax check.
    }
  }
  return CSS_COLOR_SYNTAX.test(value.trim());
}

/**
 * Narrow a wire token to a known one, warning once per unrecognised value.
 *
 * Falls back rather than throwing: a token this client does not know is an
 * expected consequence of the server being deployable independently, not an
 * error state. The lane still renders, in `neutral`, with its label intact.
 */
export function normalizeMarkerToken(value: unknown): MarkerColorToken {
  if (isMarkerColorToken(value)) return value;
  if (value != null && value !== '') {
    const key = String(value);
    if (!warnedTokens.has(key) && warnedTokens.size < MAX_WARNED_TOKENS) {
      warnedTokens.add(key);
      logger.warn(
        `Unknown marker colour token "${key}" — falling back to "${FALLBACK_MARKER_TOKEN}". ` +
          'This client is likely older than the service that sent it.'
      );
    }
  }
  return FALLBACK_MARKER_TOKEN;
}

/**
 * Index a token's hue ramp, wrapping in both directions.
 *
 * `((i % n) + n) % n` rather than a bare `%` because a caller computing an index
 * arithmetically (or a server sending a negative) must not get `undefined`
 * painted into a canvas fill. Non-integers are floored for the same reason.
 */
function hueAt(hues: readonly string[], index: number): string | undefined {
  if (hues.length === 0) return undefined;
  const i = Math.floor(index);
  if (!Number.isFinite(i)) return undefined;
  return hues[((i % hues.length) + hues.length) % hues.length];
}

/**
 * Resolve a marker's colour.
 *
 * Order — override, then hue, then the token's identity:
 *
 * 1. `colorOverride` wins outright, PROVIDED it can be painted. It exists for
 *    the case where a namespace has a brand or convention colour that no token
 *    can express — but an override that is not a CSS colour is not an override,
 *    it is an invisible lane, so it degrades to the token instead. See
 *    {@link isPaintableColor} for the defect that makes this mandatory rather
 *    than defensive. Note this branch precedes `colorHue`, so an override also
 *    flattens a lane that colours per entity — which is why the server sends one
 *    only when an operator explicitly declared a colour, never from a namespace's
 *    badging palette name.
 * 2. `colorHue` selects within the token, which is how level values, entities
 *     and severities stay distinguishable inside one lane family.
 * 3. Otherwise the token's `base` — the lane's identity colour.
 */
export function resolveMarkerColor(spec: MarkerColorSpec, palette: MarkerTokenPalette): string {
  const override = spec.colorOverride?.trim();
  if (override) {
    if (isPaintableColor(override)) return override;
    if (!warnedOverrides.has(override) && warnedOverrides.size < MAX_WARNED_TOKENS) {
      warnedOverrides.add(override);
      logger.warn(
        `Marker colour override "${override}" is not a CSS colour — falling back to the ` +
          'lane\'s token. A design-palette NAME (e.g. "sky") cannot be painted; use a hex ' +
          'value or a colour function.'
      );
    }
  }

  const token = normalizeMarkerToken(spec.colorToken);
  // A palette missing the token entirely can only happen if a caller hands in a
  // hand-built partial; fall back rather than return undefined.
  const colors = palette[token] ?? palette[FALLBACK_MARKER_TOKEN];

  if (spec.colorHue != null) {
    const hue = hueAt(colors.hues, spec.colorHue);
    if (hue) return hue;
  }
  return colors.base;
}

// Per-entity hue

/**
 * A stable hue INDEX for an entity id.
 *
 * Returns an index, not a colour, so the one mapper above stays the only thing
 * that knows about palettes: the caller passes this as `colorHue` and
 * `resolveMarkerColor` wraps it into whatever ramp the lane's token has. That is
 * also why the index is not pre-modulo'd — the hue count is a property of the
 * token, which this function deliberately does not know.
 *
 * FNV-1a, matching `identityHueFor`: stable across runs, platforms and releases,
 * which is the whole requirement. A colour that changed between two page loads
 * would be worse than no colour, because a reader would trust it.
 *
 * WHAT AGREEMENT THIS BUYS, AND WHAT IT DOES NOT
 * The key is the ENTITY, not the marker, so every row about the same person gets
 * the same hue SLOT everywhere — within a lane, and across lanes. Two lanes
 * sharing a colour token therefore paint that person identically with no
 * coordination and nothing stored per marker.
 *
 * Across lanes with DIFFERENT tokens the slot agrees but the colour does not, and
 * that is deliberate rather than a gap: the token IS the lane's identity, so
 * making an entity's colour override it would trade lane distinction — the thing
 * the token model exists for — for cross-lane entity matching. Reading the same
 * SLOT is what stays true in both directions.
 */
export function markerEntityHueIndex(entityKey: string): number {
  let hash = 0x811c9dc5;
  const key = entityKey.trim().toLowerCase();
  for (let i = 0; i < key.length; i += 1) {
    hash ^= key.charCodeAt(i);
    hash = Math.imul(hash, 0x01000193) >>> 0;
  }
  // `>>> 0` keeps it a non-negative 32-bit integer, so the mapper's wrap never
  // has to handle a negative from here.
  return hash >>> 0;
}

/**
 * Resolve one marker's colour when its lane colours BY ENTITY.
 *
 * A thin composition rather than a second mapper: the entity key becomes a hue
 * index and the existing resolver does the rest, so override precedence, unknown
 * tokens and hue wrapping behave identically to every other marker.
 *
 * An absent or blank key falls back to the lane's identity colour. A row whose
 * `colorBy` field is missing is a real case (an unidentified face, an
 * un-attributed cue), and painting it a hashed colour derived from `''` would
 * assert an entity that is not there.
 */
export function resolveEntityMarkerColor(
  spec: MarkerColorSpec,
  palette: MarkerTokenPalette,
  entityKey: string | null | undefined
): string {
  const key = entityKey?.trim();
  if (!key) return resolveMarkerColor({ ...spec, colorHue: null }, palette);
  return resolveMarkerColor({ ...spec, colorHue: markerEntityHueIndex(key) }, palette);
}

/**
 * How much of a provisional marker's own colour survives the treatment.
 *
 * Chosen to stay clearly the SAME hue while reading as unfinished. Lower and a
 * candidate stops looking like its production sibling; higher and the two are
 * indistinguishable, which is the whole defect this exists to close.
 */
const PROVISIONAL_ALPHA = 0.45;

/**
 * The provisional (candidate) treatment for a resolved marker colour.
 *
 * The spec requires a visible candidate bar to be MARKED provisional, and
 * requires it to keep its production sibling's token and hue — "the provisional
 * treatment is what distinguishes them". The Segment Metadata tab satisfies this
 * with a `DRAFT` badge, but the player canvas had nothing: a candidate bar
 * painted the identical colour at identical opacity, so on screen an unapproved
 * draft and approved content were the same bar twice. In QC that is precisely
 * the misreading that rule exists to prevent.
 *
 * Alpha is the treatment because it is the only channel available. The chroming
 * resolves a marker's style from `markerColor` alone — there is no border,
 * dash, pattern or opacity property on a marker bar — so the distinction has to
 * be carried inside the colour string itself. Ghosting the same hue says "same
 * lane, not yet real", which is the intended reading; a different hue would say
 * "different lane".
 *
 * Not the only cue: the tab still shows the `DRAFT` badge and the bar's own
 * position under its production sibling is unchanged, so this is reinforcement
 * rather than colour-only signalling.
 *
 * Unparseable input is returned untouched. A colour this cannot decompose is
 * still better painted at full strength than replaced by a guess — the caller
 * already fell back through {@link resolveMarkerColor} to get here.
 */
export function provisionalMarkerColor(color: string): string {
  return markerColorWithAlpha(color, PROVISIONAL_ALPHA);
}

/**
 * `color` at `alpha` as an `rgba()` string (canvas lanes cannot take a CSS opacity), or
 * `color` untouched when it cannot be decomposed (see {@link provisionalMarkerColor}).
 */
export function markerColorWithAlpha(color: string, alpha: number): string {
  const rgb = toRgbTriplet(color);
  if (!rgb) return color;
  return `rgba(${rgb[0]}, ${rgb[1]}, ${rgb[2]}, ${alpha})`;
}

/**
 * Decompose `#rgb`, `#rrggbb` or `rgb()/rgba()` into an `[r, g, b]` triplet.
 *
 * Deliberately narrow: these are the two forms {@link resolveMarkerColor} can
 * return (palette hexes and computed `rgb()` values). Anything else — `hsl()`,
 * `oklch()`, a named colour — returns `undefined` and is left alone rather than
 * approximated, because a wrong triplet would silently repaint a lane.
 */
function toRgbTriplet(color: string): [number, number, number] | undefined {
  const value = color.trim();

  const hex = /^#([0-9a-f]{3}|[0-9a-f]{6})$/i.exec(value);
  if (hex) {
    const digits = hex[1];
    const full =
      digits.length === 3
        ? digits
            .split('')
            .map((d) => d + d)
            .join('')
        : digits;
    return [
      Number.parseInt(full.slice(0, 2), 16),
      Number.parseInt(full.slice(2, 4), 16),
      Number.parseInt(full.slice(4, 6), 16),
    ];
  }

  const rgb = /^rgba?\(\s*([0-9.]+)[\s,]+([0-9.]+)[\s,]+([0-9.]+)/i.exec(value);
  if (rgb) {
    const parts = [rgb[1], rgb[2], rgb[3]].map((n) => Math.round(Number(n)));
    if (parts.every((n) => Number.isFinite(n) && n >= 0 && n <= 255)) {
      return [parts[0], parts[1], parts[2]];
    }
  }

  return undefined;
}
