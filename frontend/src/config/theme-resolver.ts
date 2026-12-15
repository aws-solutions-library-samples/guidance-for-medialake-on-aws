/**
 * Theme resolution pipeline.
 *
 * Pure functions that resolve any theme tier (built-in, custom, admin)
 * into a `ResolvedTheme`, then map it to CSS variable assignments.
 *
 * Pipeline: input → resolveTheme() → ResolvedTheme → resolveToCSS() → Record<string, string>
 */

import type {
  BuiltInTheme,
  BuiltInThemeId,
  CustomThemeProfile,
  AdminTheme,
  ResolvedTheme,
  SemanticColors,
  ColorMode,
  VisualMode,
  CardTokens,
  DataTableTokens,
} from './theme-types';
import { blurClassToPx, capBlurPx, elevatedBlurPx, parseRgba, parseHex } from './tokens';
import { resolveMarkerPalette } from './marker-tokens';
import { THEME_TOKEN_FIELDS, THEME_TOKEN_KEYS } from './theme-tokens';
// `identity-hues.ts` imports this module's color math, so this is a module
// cycle. It is safe by construction and deliberately kept that way: neither
// side dereferences the other's bindings at module-evaluation time (every use
// is inside a function body), and the identity seed table itself has no
// dependency on the theme system. The alternative — duplicating the seed hexes
// here — is the failure mode this import prevents.
import { IDENTITY_SEED_HUES, ASSET_KIND_HUE, identityInk } from './identity-hues';
import { logger } from '@/utils/logger';

// Color manipulation helpers (pure, no DOM)
//
// Lightness adjustments are performed in OKLCH (via OKLab) rather than by
// scaling sRGB channels — sRGB scaling shifts hue badly as colors darken
// (blues drift purple). OKLab holds hue and chroma NEARLY constant, not
// exactly: the final `oklabToHex` step clamps each sRGB channel into gamut,
// which costs some chroma and drags hue slightly. Measured over the shipped
// identity ink clamp (14 themes × 2 modes × 2 reduceEffects × 9 hues): hue
// drift ≤ 5.2°, chroma loss ≤ 19.2%. Treat these as hue-STABLE, not
// hue-preserving.

/** Parse hex to [r, g, b] */
function hexToRgb(hex: string): [number, number, number] {
  const h = hex.replace('#', '');
  return [parseInt(h.slice(0, 2), 16), parseInt(h.slice(2, 4), 16), parseInt(h.slice(4, 6), 16)];
}

/** Format [r, g, b] to hex */
function rgbToHex(r: number, g: number, b: number): string {
  const clamp = (v: number) => Math.max(0, Math.min(255, Math.round(v)));
  return `#${clamp(r).toString(16).padStart(2, '0')}${clamp(g).toString(16).padStart(2, '0')}${clamp(b).toString(16).padStart(2, '0')}`;
}

/** sRGB channel (0-255) → linear-light (0-1) */
function srgbToLinear(c: number): number {
  const v = c / 255;
  return v <= 0.04045 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4);
}

/** linear-light (0-1) → sRGB channel (0-255) */
function linearToSrgb(v: number): number {
  const c = v <= 0.0031308 ? v * 12.92 : 1.055 * Math.pow(v, 1 / 2.4) - 0.055;
  return c * 255;
}

/** Hex → OKLab [L, a, b] */
function hexToOklab(hex: string): [number, number, number] {
  const [r8, g8, b8] = hexToRgb(hex);
  const r = srgbToLinear(r8);
  const g = srgbToLinear(g8);
  const b = srgbToLinear(b8);

  const l = 0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b;
  const m = 0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b;
  const s = 0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b;

  const l_ = Math.cbrt(l);
  const m_ = Math.cbrt(m);
  const s_ = Math.cbrt(s);

  return [
    0.2104542553 * l_ + 0.793617785 * m_ - 0.0040720468 * s_,
    1.9779984951 * l_ - 2.428592205 * m_ + 0.4505937099 * s_,
    0.0259040371 * l_ + 0.7827717662 * m_ - 0.808675766 * s_,
  ];
}

/** OKLab [L, a, b] → hex (channels clamped to gamut) */
function oklabToHex(L: number, a: number, b: number): string {
  const l_ = L + 0.3963377774 * a + 0.2158037573 * b;
  const m_ = L - 0.1055613458 * a - 0.0638541728 * b;
  const s_ = L - 0.0894841775 * a - 1.291485548 * b;

  const l = l_ * l_ * l_;
  const m = m_ * m_ * m_;
  const s = s_ * s_ * s_;

  const r = 4.0767416621 * l - 3.3077115913 * m + 0.2309699292 * s;
  const g = -1.2684380046 * l + 2.6097574011 * m - 0.3413193965 * s;
  const bb = -0.0041960863 * l - 0.7034186147 * m + 1.707614701 * s;

  return rgbToHex(linearToSrgb(r), linearToSrgb(g), linearToSrgb(bb));
}

/** Darken a hex color by a percentage (0-100) in OKLCH — hue-preserving */
function darken(hex: string, percent: number): string {
  const [L, a, b] = hexToOklab(hex);
  return oklabToHex(L * (1 - percent / 100), a, b);
}

/** Lighten a hex color by a percentage (0-100) in OKLCH — hue-preserving */
function lighten(hex: string, percent: number): string {
  const [L, a, b] = hexToOklab(hex);
  return oklabToHex(L + (1 - L) * (percent / 100), a, b);
}

/** Create rgba string from hex + alpha */
export function hexToRgba(hex: string, alpha: number): string {
  const [r, g, b] = hexToRgb(hex);
  return `rgba(${r}, ${g}, ${b}, ${alpha})`;
}

/** WCAG relative luminance of a hex color (0-1) */
export function relativeLuminance(hex: string): number {
  const [r, g, b] = hexToRgb(hex);
  return 0.2126 * srgbToLinear(r) + 0.7152 * srgbToLinear(g) + 0.0722 * srgbToLinear(b);
}

/** WCAG contrast ratio between two hex colors (1-21) */
export function contrastRatio(hexA: string, hexB: string): number {
  const la = relativeLuminance(hexA);
  const lb = relativeLuminance(hexB);
  const lighter = Math.max(la, lb);
  const darker = Math.min(la, lb);
  return (lighter + 0.05) / (darker + 0.05);
}

/** Dark ink used on light primary fills (near-black, slate-tinted) */
const ON_COLOR_DARK = '#0b1220';

/**
 * Luminance threshold where white and ON_COLOR_DARK text produce equal
 * contrast on a fill (~0.20 for #0b1220). Above → dark text wins.
 */
const ON_COLOR_THRESHOLD = 0.2;

/**
 * Compute a readable text color for content sitting ON a filled background.
 * White for dark fills, near-black for light fills (Minimal/Clouds/Silk dark
 * primaries are light pastels — white text on them fails WCAG AA).
 */
export function onColor(fillHex: string): string {
  return relativeLuminance(fillHex) > ON_COLOR_THRESHOLD ? ON_COLOR_DARK : '#ffffff';
}

/** Alpha-composite a hex foreground at `alpha` over an opaque hex background. */
export function blendOver(fgHex: string, bgHex: string, alpha: number): string {
  const [fr, fg, fb] = hexToRgb(fgHex);
  const [br, bg, bb] = hexToRgb(bgHex);
  return rgbToHex(
    fr * alpha + br * (1 - alpha),
    fg * alpha + bg * (1 - alpha),
    fb * alpha + bb * (1 - alpha)
  );
}

/** WCAG 2.2 non-text contrast minimum for focus indicators. */
const FOCUS_RING_MIN_CONTRAST = 3;

/**
 * Derive a focus-ring color from the primary that is guaranteed visible
 * (≥ 3:1 non-text contrast, WCAG 2.2 SC 1.4.11) against the theme
 * background. Starts at the soft authored 0.4 alpha and raises opacity
 * only as far as needed; if even the solid primary fails, shifts its
 * OKLCH lightness. Pure and deterministic.
 */
export function deriveFocusRing(primaryHex: string, backgroundHex: string): string {
  for (const alpha of [0.4, 0.55, 0.7, 0.85, 1]) {
    const effective = blendOver(primaryHex, backgroundHex, alpha);
    if (contrastRatio(effective, backgroundHex) >= FOCUS_RING_MIN_CONTRAST) {
      return hexToRgba(primaryHex, alpha);
    }
  }
  // Solid primary still fails 3:1 — adjust lightness until it passes.
  return ensureTextContrast(primaryHex, backgroundHex, FOCUS_RING_MIN_CONTRAST);
}

/**
 * Solid focus-ring color for component focus-visible indicators (Button
 * ring, `focus-visible` outline utility). Starts from the primary and
 * shifts OKLCH lightness until it clears 3:1 against BOTH the theme
 * background and surface — aurora dark's #2563eb, for example, sits at
 * 2.83:1 against its slate surface and needs the nudge.
 */
export function deriveFocusRingSolid(
  primaryHex: string,
  backgroundHex: string,
  surfaceHex: string
): string {
  const worst =
    contrastRatio(primaryHex, backgroundHex) <= contrastRatio(primaryHex, surfaceHex)
      ? backgroundHex
      : surfaceHex;
  return ensureTextContrast(primaryHex, worst, FOCUS_RING_MIN_CONTRAST);
}

/**
 * Flatten a possibly-translucent CSS color onto an opaque hex backdrop.
 *
 * Surface tiers are authored as `rgba(...)` (glass) or hex (solid), and every
 * contrast obligation is about what the user actually SEES, so a translucent
 * tier has to be composited before `contrastRatio` can say anything about it.
 * Hex input passes through unchanged; `rgb()`/`rgba()` is composited.
 */
export function flattenOver(color: string, backdropHex: string): string {
  const value = color.trim();
  if (value.startsWith('#')) return value;
  const { rgb, alpha } = parseRgba(value);
  const [r, g, b] = rgb.split(' ').map(Number);
  return blendOver(rgbToHex(r, g, b), backdropHex, alpha);
}

/**
 * Push a NON-TEXT color's OKLCH lightness away from a backdrop until it clears
 * `target` (3:1 for WCAG 1.4.11 non-text contrast).
 *
 * Distinct from `ensureTextContrast`, which always drives toward the
 * maximum-contrast ink for the backdrop: this preserves the seed's intent
 * RELATIVE to the backdrop, so a ground authored darker than the page stays
 * darker instead of flipping to a light grey on a dark theme. When the
 * preferred direction runs out of gamut (a near-black ground on frost dark's
 * pure-black background) it flips, because a visible ground in the other
 * direction beats an invisible one in the right direction.
 *
 * Only LIGHTNESS is steered. Hue and chroma are held as steady as OKLab
 * allows, but not preserved exactly — the per-channel sRGB clamp in
 * `oklabToHex` costs chroma as the color moves. Measured across the shipped
 * identity ink clamp: hue drift ≤ 5.2°, chroma loss ≤ 19.2% (worst case
 * tokyo-night light, whose near-white solid surface forces the longest move).
 * ~5° in OKLCH is below the perceptual just-noticeable difference, so the hue
 * still reads as itself; the chroma loss is visible as a slightly less
 * saturated glyph, which is the price of it being visible at all.
 */
export function ensureSurfaceContrast(hex: string, backdropHex: string, target = 3): string {
  if (contrastRatio(hex, backdropHex) >= target) return hex;
  const preferDarker = relativeLuminance(hex) <= relativeLuminance(backdropHex);
  return (
    shiftLightnessUntilContrast(hex, backdropHex, target, !preferDarker) ??
    shiftLightnessUntilContrast(hex, backdropHex, target, preferDarker) ??
    (relativeLuminance(backdropHex) > 0.5 ? ON_COLOR_DARK : '#ffffff')
  );
}

/**
 * Step OKLCH lightness in one direction until `target` is met; `null` when the
 * direction runs out of range without reaching it.
 */
function shiftLightnessUntilContrast(
  hex: string,
  backdropHex: string,
  target: number,
  lighten: boolean
): string | null {
  const [startL, a, b] = hexToOklab(hex);
  let L = startL;
  for (let i = 0; i < 60; i++) {
    L = lighten ? Math.min(1, L + 0.02) : Math.max(0, L - 0.02);
    const next = oklabToHex(L, a, b);
    if (contrastRatio(next, backdropHex) >= target) return next;
    if (L <= 0 || L >= 1) return null;
  }
  return null;
}

/**
 * Clamp a color until it clears `target` against EVERY backdrop it can sit on
 * (a selection ring crosses the page background and the card surface alike).
 * Iterates against the current worst backdrop; same-polarity backdrops — which
 * is what every built-in theme authors — converge in one pass.
 */
function ensureContrastAgainstAll(
  hex: string,
  backdrops: readonly string[],
  target: number
): string {
  let current = hex;
  for (let i = 0; i < 4; i++) {
    const worst = backdrops.reduce((a, b) =>
      contrastRatio(current, a) <= contrastRatio(current, b) ? a : b
    );
    if (contrastRatio(current, worst) >= target) return current;
    current = ensureSurfaceContrast(current, worst, target);
  }
  return current;
}

/**
 * Adjust a color's OKLCH lightness until it reaches AA contrast (≥ 4.5:1)
 * against the given background. Steers lightness only — hue and chroma are
 * held as steady as OKLab allows rather than preserved exactly (see the module
 * header for the measured gamut-clamp drift). Pure and deterministic.
 */
export function ensureTextContrast(hex: string, backgroundHex: string, target = 4.5): string {
  let current = hex;
  if (contrastRatio(current, backgroundHex) >= target) return current;

  const bgIsLight = relativeLuminance(backgroundHex) > 0.5;
  let [L, a, b] = hexToOklab(hex);

  for (let i = 0; i < 40; i++) {
    L = bgIsLight ? Math.max(0, L - 0.02) : Math.min(1, L + 0.02);
    current = oklabToHex(L, a, b);
    if (contrastRatio(current, backgroundHex) >= target) return current;
  }
  // Fall back to maximum-contrast ink for this background
  return bgIsLight ? ON_COLOR_DARK : '#ffffff';
}

// Layer 2: Derived token engine (universal formulas)

export interface DerivedTokens {
  focusRing: string;
  selectedRowBg: string;
  selectedRowHoverBg: string;
  rowHoverBg: string;
  primaryHover: string;
  primaryActive: string;
  /** Readable text color on a primary fill — white or near-black by luminance */
  onPrimary: string;
  /** Low-alpha primary tint for tonal/selected backgrounds */
  primarySubtle: string;
  /** Slightly stronger tint for hover-while-selected states */
  primarySubtleHover: string;
  /** AA-safe primary for use AS text (links, selected labels) on the theme background */
  primaryText: string;
  sortIndicator: string;
  cardSelectedRing: string;
  inputFocusBorder: string;
  linkColor: string;
  linkHover: string;
}

/**
 * Derive tokens from the 8 SemanticColors using universal formulas.
 * These rules are the same for all themes — no per-theme overrides.
 *
 * Hover/active fills are solid derived colors (OKLCH lightness shifts), never
 * opacity tricks — translucent hover states break contrast over glass.
 */
export function deriveTokens(colors: SemanticColors, mode: ColorMode): DerivedTokens {
  const isLight = mode === 'light';
  // Very dark fills (near-black primaries) hover lighter; everything else darker.
  const fillIsVeryDark = relativeLuminance(colors.primary) < 0.1;
  return {
    focusRing: deriveFocusRing(colors.primary, colors.background),
    selectedRowBg: hexToRgba(colors.primary, 0.1),
    selectedRowHoverBg: hexToRgba(colors.primary, 0.15),
    rowHoverBg: isLight ? 'rgba(0, 0, 0, 0.03)' : 'rgba(255, 255, 255, 0.04)',
    primaryHover: fillIsVeryDark ? lighten(colors.primary, 12) : darken(colors.primary, 8),
    primaryActive: fillIsVeryDark ? lighten(colors.primary, 20) : darken(colors.primary, 16),
    onPrimary: onColor(colors.primary),
    primarySubtle: hexToRgba(colors.primary, isLight ? 0.1 : 0.16),
    primarySubtleHover: hexToRgba(colors.primary, isLight ? 0.16 : 0.22),
    primaryText: ensureTextContrast(colors.primary, colors.background),
    sortIndicator: hexToRgba(colors.primary, 0.8),
    cardSelectedRing: colors.primary,
    inputFocusBorder: hexToRgba(colors.primary, 0.6),
    linkColor: colors.primary,
    linkHover: darken(colors.primary, 15),
  };
}

// Card extension tokens (status chips, progress, action bar, metadata)

/**
 * Derives the card-extension CSS vars from the already-resolved palette.
 *
 * Pure and deterministic; chip text colors pass ensureTextContrast against
 * the theme background (the alpha'd chip fill composites over the card/page
 * background, so the page background is the effective worst-case surface),
 * guaranteeing ≥ 4.5:1 for every theme × mode without hand-tuning.
 *
 * `restricted` and `failed` share the danger hue in v1 but keep separate
 * vars so they can diverge later without touching call sites.
 */
export function deriveCardExtensionTokens(
  status: ResolvedTheme['status'],
  colors: SemanticColors,
  card: CardTokens,
  mode: ColorMode
): Record<string, string> {
  const alpha = mode === 'light' ? 0.12 : 0.2;
  const chip = (base: string) => ({
    bg: hexToRgba(base, alpha),
    text: ensureTextContrast(base, colors.background),
  });
  const restricted = chip(status.danger);
  const failed = chip(status.danger);
  const processing = chip(colors.primary);
  const pending = chip(status.warning);
  return {
    '--card-status-restricted-bg': restricted.bg,
    '--card-status-restricted-text': restricted.text,
    '--card-status-processing-bg': processing.bg,
    '--card-status-processing-text': processing.text,
    '--card-status-failed-bg': failed.bg,
    '--card-status-failed-text': failed.text,
    '--card-status-pending-bg': pending.bg,
    '--card-status-pending-text': pending.text,
    '--card-progress-track': hexToRgba(colors.text, 0.1),
    '--card-progress-fill': colors.primary,
    '--card-actionbar-bg': hexToRgba(colors.background, mode === 'light' ? 0.85 : 0.7),
    '--card-actionbar-border': card.border,
    '--card-actionbar-icon': colors.textSecondary,
    '--card-actionbar-icon-active': ensureTextContrast(colors.primary, colors.background),
    // Labels follow the text-tertiary tier (quieter than secondary — the
    // same derivation resolveToCSS uses for --color-text-tertiary), values
    // stay full-strength text.
    '--card-metadata-label': hexToRgba(colors.textSecondary, 0.75),
    '--card-metadata-value': colors.text,
  };
}

// Entity-view feature tokens (`--ev-*`)

/**
 * The surface tiers the entity-view feature tokens are measured against.
 * Both may be translucent (`rgba(...)` in glass mode) — `deriveFeatureTokens`
 * flattens them over the page background before measuring anything.
 */
export interface FeatureTokenSurfaces {
  /** `--surface-bg`: the card/glass tier the flag + accent chips sit on. */
  readonly surfaceBg: string;
  /** `--surface-elevated-bg`: the Graph Modal shell the graph labels sit on. */
  readonly elevatedBg: string;
}

/**
 * design-system spec reference values for the seven feature token pairs (frontmatter
 * `colors:`). These are SEEDS, not shipped values: a fixed hex cannot be
 * assumed to clear its obligation across 14 themes × 2 modes, so
 * `deriveFeatureTokens` clamps each one against the surface it actually sits on
 * — the `deriveCardExtensionTokens` precedent, where AA holds by construction
 * rather than by hand-tuning.
 */
const FEATURE_TOKEN_SEEDS = {
  light: {
    selection: '#2563eb',
    graphNodeLabel: '#1e293b',
    graphEdgeLabel: '#64748b',
    graphEdge: '#0f172a',
    graphEdgeAnchored: '#7c3aed',
    markerGround: '#f1f5f9',
    pinRing: '#ffffff',
    flagSuperseded: '#c2410c',
    accentPositive: '#047857',
    // The five-step categorical ramp (`--ev-cat-1..5`) —
    // sky, amber, emerald, rose, violet, in SLOT order. Slot order is meaningful: a
    // known closed edge vocabulary takes its slots in declared order, so
    // `depictionScope` reads exterior=sky, interior=amber, full=violet, matching the
    // mockups. The light seeds are one shade darker than the dark ones because the
    // marker ground they sit on is a light slab.
    categories: ['#0284c7', '#b45309', '#047857', '#e11d48', '#7c3aed'],
  },
  dark: {
    selection: '#5b8dfd',
    graphNodeLabel: '#e2e8f0',
    graphEdgeLabel: '#94a3b8',
    graphEdge: '#ffffff',
    graphEdgeAnchored: '#a78bfa',
    markerGround: '#0f1524',
    pinRing: '#dbeafe',
    flagSuperseded: '#fdba74',
    accentPositive: '#6ee7b7',
    categories: ['#38bdf8', '#fbbf24', '#34d399', '#fb7185', '#a78bfa'],
  },
} as const;

/**
 * How many steps the categorical ramp has — the slot count `linking/linkedRows.ts`
 * wraps category values into. Exported so the two cannot disagree about it.
 */
export const EV_CATEGORY_COUNT = FEATURE_TOKEN_SEEDS.dark.categories.length;

/**
 * Graph stroke alphas, from the design-system spec's Graph Modal section.
 *
 * Declared as named constants rather than inlined so the three call sites below
 * cannot drift, and so the numbers are greppable against the spine.
 */
const GRAPH_EDGE_ALPHA = 0.22;
const GRAPH_EDGE_ANCHORED_ALPHA = 0.6;
const GRAPH_CHIP_BORDER_ALPHA = 0.35;

/**
 * The hue the `accent-positive` chip is washed with — pinned by the spine's
 * Colors table as `rgba(16, 185, 129, .13)`, i.e. emerald-500, NOT the ink hue.
 * `flag-superseded` has no separate tint value in the spine, so its chip is
 * washed with its own ink hue (same family, one value to reason about).
 */
const ACCENT_POSITIVE_TINT_HUE = '#10b981';

/** Chip tint alphas — the spine's stated ~.13–.16 band, one per mode. */
const FEATURE_CHIP_TINT_ALPHA = { light: 0.13, dark: 0.16 } as const;

/** WCAG 1.4.11 non-text contrast — rings, grounds, outlines. */
const NON_TEXT_MIN_CONTRAST = 3;

/**
 * The alpha of the MUTED text tier (`--color-text-tertiary`). Shared with
 * `resolveToCSS` so the platform tertiary token and the micro-safe token below
 * cannot drift into describing different greys.
 */
const MUTED_TIER_ALPHA = 0.75;

/**
 * Derive the entity-view feature tokens (`--ev-*`) from the resolved palette.
 *
 * Pure and deterministic. Every token is clamped for the obligation its ROLE
 * carries, which is why the derivations differ rather than sharing one formula:
 *
 * - `selection` is a non-text ring crossing the page frame and the canvas, so
 *   it clears 3:1 against BOTH background and surface.
 * - the graph labels are text on the modal shell, so they clear 4.5:1 against
 *   the elevated tier flattened over the background.
 * - `marker-ground` is a GROUND FILL and carries NO self-contrast obligation —
 *   it ships as the spine seed, unclamped. `pin-ring` then clears 3:1 against
 *   it, because the ring is the boundary the user actually sees.
 * - the two chips are text on their OWN tint over glass over the background:
 *   two composite passes, then AA on the result. Their `-bg` pair is emitted
 *   alongside so a caller can never pair the ink with a different wash.
 * - `micro-muted` is the muted text tier made safe for the micro type scale:
 *   clamped to 4.5:1 against the surface tier, because the platform's
 *   `--color-text-tertiary` fails AA over glass in 16 of 28 theme × mode
 *   combos and micro sizes get no large-text exemption.
 * - `cat-1..5` are the categorical ramp a map pin's outer ring and a timeline
 *   bar's border paint. Non-text marks ON the
 *   marker ground, so — exactly like `pin-ring` — each clears 3:1 against the
 *   UNCLAMPED ground. A category is never colour-alone: the legend and the bar
 *   label carry its text.
 */
export function deriveFeatureTokens(
  colors: SemanticColors,
  surfaces: FeatureTokenSurfaces,
  mode: ColorMode
): Record<string, string> {
  const seeds = FEATURE_TOKEN_SEEDS[mode];
  const tintAlpha = FEATURE_CHIP_TINT_ALPHA[mode];

  // Effective (opaque) tiers — what the user actually sees through the glass.
  const glass = flattenOver(surfaces.surfaceBg, colors.background);
  const elevated = flattenOver(surfaces.elevatedBg, colors.background);

  // A GROUND has no self-contrast requirement, so this ships the seed verbatim.
  // The spine's own reference render makes the point: its dark marker ground
  // (#0f1524) sits at ~1.1:1 on the page (#0b0b0d) — the visible boundary in
  // that render is the pin RING against the ground, never the ground against
  // the page. Clamping it to "3:1 vs background" engaged in 28 of 28 combos and
  // replaced the authored slate-100 inset / dark slab with mid-grey slabs, i.e.
  // it deleted the token's whole visual purpose to satisfy an obligation the
  // token does not have. The obligation lives on `--ev-pin-ring` below.
  const markerGround = seeds.markerGround;

  const chip = (ink: string, tintHue: string) => ({
    bg: hexToRgba(tintHue, tintAlpha),
    text: ensureTextContrast(ink, blendOver(tintHue, glass, tintAlpha)),
  });
  const flag = chip(seeds.flagSuperseded, seeds.flagSuperseded);
  const accent = chip(seeds.accentPositive, ACCENT_POSITIVE_TINT_HUE);
  // One `--ev-cat-N` per ramp step, 1-based to match the Tailwind names
  // (`ring-ev-cat-1`), each clamped like `--ev-pin-ring` against the same ground.
  const categories: Record<string, string> = {};
  seeds.categories.forEach((seed, index) => {
    categories[`--ev-cat-${index + 1}`] = ensureSurfaceContrast(
      seed,
      markerGround,
      NON_TEXT_MIN_CONTRAST
    );
  });

  return {
    '--ev-selection': ensureContrastAgainstAll(
      seeds.selection,
      [colors.background, colors.surface],
      NON_TEXT_MIN_CONTRAST
    ),
    '--ev-graph-node-label': ensureTextContrast(seeds.graphNodeLabel, elevated),
    '--ev-graph-edge-label': ensureTextContrast(seeds.graphEdgeLabel, elevated),
    // The graph's three STROKE values. Deliberately NOT clamped, for
    // the same reason `--ev-marker-ground` is not: an edge's meaning is carried by
    // its LABEL — mono text on `--ev-graph-edge-label`, which IS AA-clamped above
    // — and the line is the connector, not the message. Clamping a 0.22 hairline
    // to 3:1 would repaint the design system's specified weight without making anything
    // legible that was not already legible. The alphas are the spine's.
    '--ev-graph-edge': hexToRgba(seeds.graphEdge, GRAPH_EDGE_ALPHA),
    '--ev-graph-edge-anchored': hexToRgba(seeds.graphEdgeAnchored, GRAPH_EDGE_ANCHORED_ALPHA),
    '--ev-graph-chip-border': hexToRgba(seeds.graphEdge, GRAPH_CHIP_BORDER_ALPHA),
    '--ev-marker-ground': markerGround,
    '--ev-pin-ring': ensureSurfaceContrast(seeds.pinRing, markerGround, NON_TEXT_MIN_CONTRAST),
    '--ev-flag-superseded': flag.text,
    '--ev-flag-superseded-bg': flag.bg,
    '--ev-accent-positive': accent.text,
    '--ev-accent-positive-bg': accent.bg,
    // The MICRO-SAFE muted tier. Starts from the same value as
    // `--color-text-tertiary` (textSecondary at 75%) so the two read alike at
    // normal sizes, then clamps to AA against the surface tier. The platform
    // tertiary token cannot be clamped — it is shared, translucent by design,
    // and used far outside this feature — but it measures 2.87–4.49:1 over the
    // surface tier in 16 of 28 theme × mode combos (worst: aurora light 2.96,
    // frost light 3.04, mist light 3.11). Micro tiers are NORMAL text for WCAG,
    // so there is no exemption to lean on. RULE: micro-tier muted text uses
    // `--ev-micro-muted` (Tailwind `text-ev-micro-muted`), NEVER
    // `text-text-tertiary`, which is not usable below `text-xs`.
    '--ev-micro-muted': ensureTextContrast(
      blendOver(colors.textSecondary, glass, MUTED_TIER_ALPHA),
      glass
    ),
    ...categories,
  };
}

// Identity ink tokens (`--identity-*-ink`)

/**
 * Derive the PAINTABLE half of the identity raw/ink split — one
 * `--identity-{slug}-ink` per seeded entity type plus the asset kind.
 *
 * The raw `--identity-*` hues are the contract: mode-invariant, declared once
 * in `index.css`'s `:root`, never routed through this resolver. But every one
 * of the nine seeds is authored for the dark reference render, and every one
 * measures 1.10:1 – 2.98:1 against a light theme's surface tier (126 of 252
 * hue × theme × mode combos fail 3:1; worst tokyo-night light person 1.10,
 * location 1.13). A raw hue painted as a glyph or a ring there is invisible.
 *
 * So the ink is what ships to `text-identity-*` / `ring-identity-*`, exactly
 * the way `--tier-*-raw` / `--tier-*-ink` already works for the status tiers —
 * and, like that precedent, BOTH halves exist as CSS vars so a component never
 * has to know the clamp exists.
 *
 * `surfaceBg` is the RESOLVED surface tier (`--surface-bg`), which is the glass
 * tier for glass themes and the opaque solid tier for `surfaceStyle: 'solid'`
 * themes and for any `reduceEffects` session — so the clamp follows what is
 * actually rendered rather than a tier that may never paint.
 */
export function deriveIdentityInkTokens(
  surfaceBg: string,
  backgroundHex: string
): Record<string, string> {
  const surface = flattenOver(surfaceBg, backgroundHex);
  const vars: Record<string, string> = {};
  for (const [slug, hue] of Object.entries(IDENTITY_SEED_HUES)) {
    vars[`--identity-${slug}-ink`] = identityInk(hue, surface);
  }
  vars['--identity-asset-ink'] = identityInk(ASSET_KIND_HUE, surface);
  return vars;
}

/** Minimum contrast of a field box's hairline against its group card (decorative, ~2:1). */
export const FIELD_BOX_EDGE_MIN = 1.9;
/** Minimum contrast of a meaningful outline (WCAG 1.4.11 non-text). */
export const FIELD_OUTLINE_MIN = 3;

/**
 * Field-panel tokens for the node settings panel's open groups and parameter boxes.
 *
 * Derived per theme, mode and colour schema because two of them follow
 * `colors.primary`, which a schema replaces: an open group's outline is the
 * primary clamped to 3:1 against the card it outlines, since a schema may put
 * the primary below that (Monochrome's #111827 on a dark card).
 *
 * - `--field-group-card` / `--field-box-bg`: the darker and the lighter of the
 *   page background and the surface, so a box reads as raised on its card in
 *   either mode.
 * - `--field-box-edge`: the border pushed to a decorative ~2:1 on the card.
 * - `--field-group-outline` / `--field-group-problem-outline`: the primary,
 *   and the neutral border, each at 3:1 on the card. A group holding a problem
 *   swaps to the neutral outline so the warning ring inside it is the only
 *   coloured mark.
 *
 * `surface` and `border` can be authored translucent, so both are flattened
 * over the opaque colour beneath them before any contrast is measured.
 */
export function deriveFieldPanelTokens(colors: SemanticColors): Record<string, string> {
  const background = flattenOver(colors.background, '#000000');
  const surface = flattenOver(colors.surface, background);
  const backgroundIsDarker = relativeLuminance(background) <= relativeLuminance(surface);
  const card = backgroundIsDarker ? background : surface;
  const box = backgroundIsDarker ? surface : background;
  const border = flattenOver(colors.border, card);
  return {
    '--field-group-card': card,
    '--field-box-bg': box,
    '--field-box-edge': ensureTextContrast(border, card, FIELD_BOX_EDGE_MIN),
    '--field-group-outline': ensureTextContrast(colors.primary, card, FIELD_OUTLINE_MIN),
    '--field-group-problem-outline': ensureTextContrast(border, card, FIELD_OUTLINE_MIN),
  };
}

// resolveTheme — main entry point

type ThemeInput =
  | { tier: 'builtin'; theme: BuiltInTheme }
  | {
      tier: 'custom';
      profile: CustomThemeProfile;
      builtInThemes: Record<BuiltInThemeId, BuiltInTheme>;
    }
  | { tier: 'admin'; adminTheme: AdminTheme; builtInThemes: Record<BuiltInThemeId, BuiltInTheme> };

/**
 * Resolve any theme tier to a normalized ResolvedTheme.
 *
 * Themes own their surface identity (`surfaceStyle`); the user's only
 * effect-related input is `reduceEffects` — an accessibility/performance
 * setting that keeps the theme palette but resolves the opaque solid
 * surface tier (zero blur, conservative saturation, no grain) and softens
 * glow. Glass vs solid is no longer a user-facing mode.
 */
export function resolveTheme(
  input: ThemeInput,
  colorMode: ColorMode,
  reduceEffects: boolean
): ResolvedTheme {
  switch (input.tier) {
    case 'builtin':
      return resolveBuiltIn(input.theme, colorMode, reduceEffects);
    case 'custom':
      return resolveCustomProfile(input.profile, input.builtInThemes, colorMode, reduceEffects);
    case 'admin':
      return resolveAdminTheme(input.adminTheme, input.builtInThemes, colorMode, reduceEffects);
  }
}

/**
 * Compute the resolved surface tier for a theme + reduceEffects pair.
 * Solid-first themes (classic, studio) are always 'solid'; reduceEffects
 * resolves the solid tier for glass-first themes too — the theme's authored
 * solid tokens ARE its reduced-effect presentation, preserving palette.
 */
export function effectiveSurfaceTier(theme: BuiltInTheme, reduceEffects: boolean): VisualMode {
  // 'hybrid' themes resolve the glass tier (their restraint is authored in
  // the glass token values); only 'solid' and reduce-effects force solid.
  return theme.surfaceStyle === 'solid' || reduceEffects ? 'solid' : 'glass';
}

// Built-in theme resolution

function resolveBuiltIn(
  theme: BuiltInTheme,
  colorMode: ColorMode,
  reduceEffects: boolean
): ResolvedTheme {
  const colors = theme.colors[colorMode];
  return {
    id: theme.id,
    tier: 'builtin',
    displayName: theme.displayName,
    colorMode,
    visualMode: effectiveSurfaceTier(theme, reduceEffects),
    reduceEffects,
    experience: theme.experience,
    backgroundPresetId: theme.defaultBackground,
    colors,
    glass: theme.glass[colorMode],
    solid: theme.solid[colorMode],
    card: theme.card[colorMode],
    entity: theme.entity[colorMode],
    panel: theme.panel[colorMode],
    dataTable: theme.dataTable[colorMode],
    typography: theme.typography,
    effects: theme.effects,
    // Marker tokens resolve to a COMPLETE palette for this mode: per-token
    // defaulting from the built-ins, so a theme predating the field (all of
    // them) or predating a token added later still paints every marker.
    markerPalette: resolveMarkerPalette(theme.markerPalette, colorMode),
    status: {
      danger: colorMode === 'light' ? '#dc2626' : '#f87171',
      // green-700 / amber-700: previous 600-level shades failed AA as text on white
      success: colorMode === 'light' ? '#15803d' : '#4ade80',
      warning: colorMode === 'light' ? '#b45309' : '#facc15',
    },
  };
}

// applyTokenOverrides — validated override application onto ResolvedTheme

/** Groups whose fields applyTokenOverrides can rewrite directly. */
type OverridableGroup = 'card' | 'entity' | 'panel' | 'dataTable';

/**
 * Apply validated token overrides to a resolved theme.
 *
 * - Keys NOT in THEME_TOKEN_KEYS are logged and skipped: arbitrary CSS
 *   variables are not managed by the theme system.
 * - Field-backed keys rewrite the corresponding ResolvedTheme field, so
 *   everything derived from that field (hover fills, AA-safe text, card
 *   ring, data-table accents) recomputes coherently.
 * - Derived/computed keys (mapping `{ group: 'css' }`) are stored in
 *   `cssVarOverrides`, which resolveToCSS applies as the final step.
 *
 * When `--color-primary` (or any semantic color) is overridden WITHOUT an
 * explicit override for the primary-derived card/data-table accents, those
 * accents are recomputed from the new palette — preserving the visual
 * behavior of the retired colorSchema/accentPair runtime path.
 */
export function applyTokenOverrides(
  baseResolved: ResolvedTheme,
  overrides: Record<string, string>
): ResolvedTheme {
  const entries = Object.entries(overrides ?? {});
  if (entries.length === 0) return baseResolved;

  const colors = { ...baseResolved.colors } as Record<string, string>;
  const status = { ...baseResolved.status } as Record<string, string>;
  const typography = { ...baseResolved.typography } as Record<string, string | number>;
  const glass = { ...baseResolved.glass } as Record<string, string | number>;
  const solid = { ...baseResolved.solid } as Record<string, string>;
  const groups: Record<OverridableGroup, Record<string, string>> = {
    card: { ...baseResolved.card },
    entity: { ...baseResolved.entity },
    panel: { ...baseResolved.panel },
    dataTable: { ...baseResolved.dataTable },
  };
  const cssVarOverrides: Record<string, string> = { ...baseResolved.cssVarOverrides };

  let colorsChanged = false;
  // Track explicit overrides so palette-derived recomputation never clobbers
  // a value the user set on purpose.
  const explicitKeys = new Set<string>();

  for (const [key, value] of entries) {
    const mapping = THEME_TOKEN_FIELDS[key];
    if (!mapping) {
      logger.warn('[theme-resolver] Ignoring override for unknown theme token', { key });
      continue;
    }
    explicitKeys.add(key);

    switch (mapping.group) {
      case 'colors':
        colors[mapping.field] = value;
        colorsChanged = true;
        break;
      case 'status':
        status[mapping.field] = value;
        break;
      case 'typography':
        typography[mapping.field] = mapping.numeric ? Number(value) : value;
        break;
      case 'surface':
        // Visual-mode dependent: glass owns every surface field; solid owns
        // the shared background/border/hover/shadow subset.
        if (mapping.numeric) {
          glass[mapping.field] = Number(value);
        } else {
          glass[mapping.field] = value;
          if (mapping.field in solid) solid[mapping.field] = value;
        }
        break;
      case 'css':
        cssVarOverrides[key] = value;
        break;
      default:
        groups[mapping.group][mapping.field] = value;
        break;
    }
  }

  // Recompute palette-derived accents unless explicitly overridden.
  if (colorsChanged) {
    const derived = deriveTokens(colors as unknown as SemanticColors, baseResolved.colorMode);
    if (!explicitKeys.has('--card-selected-ring')) {
      groups.card.selectedRing = derived.cardSelectedRing;
    }
    if (!explicitKeys.has('--dt-focus-ring')) groups.dataTable.focusRing = derived.focusRing;
    if (!explicitKeys.has('--dt-sort-color')) groups.dataTable.sortColor = colors.primary;
    if (!explicitKeys.has('--dt-row-selected-bg')) {
      groups.dataTable.rowSelectedBg = derived.selectedRowBg;
    }
    if (!explicitKeys.has('--dt-row-selected-hover-bg')) {
      groups.dataTable.rowSelectedHoverBg = derived.selectedRowHoverBg;
    }
    if (!explicitKeys.has('--dt-row-hover-bg')) groups.dataTable.rowHoverBg = derived.rowHoverBg;
    // Column-resize affordances are authored as primary tints in every
    // theme — recompute them so a palette override doesn't leave the
    // resize handle stuck on the base theme's accent.
    if (!explicitKeys.has('--dt-resize-handle')) {
      groups.dataTable.resizeHandle = hexToRgba(colors.primary, 0.3);
    }
    if (!explicitKeys.has('--dt-resize-handle-active')) {
      groups.dataTable.resizeHandleActive = colors.primary;
    }
  }

  return {
    ...baseResolved,
    colors: colors as unknown as ResolvedTheme['colors'],
    status: status as unknown as ResolvedTheme['status'],
    typography: typography as unknown as ResolvedTheme['typography'],
    glass: glass as unknown as ResolvedTheme['glass'],
    solid: solid as unknown as ResolvedTheme['solid'],
    card: groups.card as unknown as CardTokens,
    entity: groups.entity as unknown as ResolvedTheme['entity'],
    panel: groups.panel as unknown as ResolvedTheme['panel'],
    dataTable: groups.dataTable as unknown as DataTableTokens,
    // Attach only when non-empty — an explicit `undefined` entry would trip
    // the zero-undefined completeness invariant on ResolvedTheme.
    ...(Object.keys(cssVarOverrides).length > 0 ? { cssVarOverrides } : {}),
  };
}

// Custom profile resolution

function resolveCustomProfile(
  profile: CustomThemeProfile,
  builtInThemes: Record<BuiltInThemeId, BuiltInTheme>,
  colorMode: ColorMode,
  reduceEffects: boolean
): ResolvedTheme {
  const base = builtInThemes[profile.baseThemeId];
  if (!base) {
    // Fallback to aurora if base theme not found
    return resolveBuiltIn(builtInThemes.aurora, colorMode, reduceEffects);
  }

  // Base theme + validated token overrides — presets are editor-only.
  const baseResolved = resolveBuiltIn(base, colorMode, reduceEffects);
  const overridden = applyTokenOverrides(baseResolved, profile.tokenOverrides);

  return {
    ...overridden,
    id: profile.id,
    tier: 'custom',
    displayName: profile.name,
    colorMode: profile.colorMode,
    backgroundPresetId: profile.backgroundPresetId,
  };
}

// Admin theme resolution

function resolveAdminTheme(
  adminTheme: AdminTheme,
  builtInThemes: Record<BuiltInThemeId, BuiltInTheme>,
  colorMode: ColorMode,
  reduceEffects: boolean
): ResolvedTheme {
  const base = builtInThemes[adminTheme.baseThemeId] ?? builtInThemes.aurora;

  // Base theme + validated token overrides — presets are editor-only.
  const baseResolved = resolveBuiltIn(base, colorMode, reduceEffects);

  // AdminTheme's structured typography sub-object applies first; explicit
  // --font-* tokenOverrides (applied after) win over it.
  const withTypography: ResolvedTheme = adminTheme.typography
    ? { ...baseResolved, typography: { ...baseResolved.typography, ...adminTheme.typography } }
    : baseResolved;

  const overridden = applyTokenOverrides(withTypography, adminTheme.tokenOverrides);

  return {
    ...overridden,
    id: adminTheme.id,
    tier: 'admin',
    displayName: adminTheme.name,
    colorMode,
    backgroundPresetId: adminTheme.backgroundPresetId,
  };
}

// resolveToCSS — maps ResolvedTheme to CSS variable assignments

/**
 * Backdrop saturation above ~180% shifts hues behind glass and hurts text
 * legibility. Theme definitions keep their authored values (neon declares
 * 200%/220% as identity); the emitted CSS is clamped at this ceiling.
 */
export const SATURATE_MAX_PERCENT = 180;

/** Clamp a CSS percentage string (e.g. '220%') to SATURATE_MAX_PERCENT. */
export function capSaturate(value: string): string {
  const parsed = Number.parseFloat(value);
  if (Number.isNaN(parsed)) return value;
  return `${Math.min(parsed, SATURATE_MAX_PERCENT)}%`;
}

/**
 * Elevated inner shadow: boost the alpha of the base glass inner shadow by
 * 1.5× (capped at 1). Previously computed imperatively in ThemeContext;
 * lives here so every theme-owned variable flows through resolveToCSS and
 * the THEME_TOKEN_FIELDS completeness invariant.
 */
export function boostInnerShadowAlpha(innerShadow: string): string {
  return innerShadow.replace(
    /rgba\(([^,]+),\s*([^,]+),\s*([^,]+),\s*([^)]+)\)/,
    (_match, r, g, b, a) => {
      const boosted = Math.min(1, parseFloat(a) * 1.5);
      return `rgba(${r}, ${g}, ${b}, ${boosted.toFixed(3).replace(/0+$/, '').replace(/\.$/, '')})`;
    }
  );
}

/**
 * Pure function: maps a ResolvedTheme to a flat Record of CSS variable
 * name → value. This replaces the imperative setProperty loop in ThemeContext.
 * Overrides are baked into the ResolvedTheme by applyTokenOverrides()
 * (fields + cssVarOverrides) — there is no direct override path here.
 */
export function resolveToCSS(theme: ResolvedTheme): Record<string, string> {
  const { colors, glass, solid, card, entity, panel, dataTable, typography, status, visualMode } =
    theme;

  const vars: Record<string, string> = {};

  // Semantic colors
  vars['--color-primary'] = colors.primary;
  vars['--color-secondary'] = colors.secondary;
  vars['--color-accent'] = colors.accent;
  vars['--color-background'] = colors.background;
  vars['--color-surface'] = colors.surface;
  vars['--color-border'] = colors.border;
  vars['--color-text'] = colors.text;
  vars['--color-text-secondary'] = colors.textSecondary;

  // Derived interaction tokens — solid hover/active fills, tonal tints,
  // luminance-computed on-primary ink, AA-safe primary-as-text.
  const derived = deriveTokens(colors, theme.colorMode);
  vars['--color-primary-hover'] = derived.primaryHover;
  vars['--color-primary-active'] = derived.primaryActive;
  vars['--color-primary-subtle'] = derived.primarySubtle;
  vars['--color-primary-subtle-hover'] = derived.primarySubtleHover;
  vars['--color-primary-text'] = derived.primaryText;
  vars['--color-text-on-primary'] = derived.onPrimary;
  vars['--color-secondary-text'] = ensureTextContrast(colors.secondary, colors.background);
  // Soft primary halo for drop-shadow glows (SecondaryMenu active state).
  vars['--color-primary-glow'] = hexToRgba(colors.primary, 0.4);
  // Solid focus-ring for focus-visible indicators — WCAG 2.2 non-text
  // contrast (≥ 3:1) assured against both background and surface.
  vars['--color-focus-ring'] = deriveFocusRingSolid(
    colors.primary,
    colors.background,
    colors.surface
  );
  // Tertiary text tier — quieter than textSecondary (timestamps, counts).
  // NOT AA-safe below `text-xs`: see `--ev-micro-muted` in deriveFeatureTokens.
  vars['--color-text-tertiary'] = hexToRgba(colors.textSecondary, MUTED_TIER_ALPHA);
  // Subtle alternate fill for inline containers (code chips, hover rows).
  vars['--color-surface-variant'] =
    theme.colorMode === 'light' ? 'rgba(0, 0, 0, 0.04)' : 'rgba(255, 255, 255, 0.06)';

  // Status
  vars['--color-danger'] = status.danger;
  vars['--color-success'] = status.success;
  vars['--color-warning'] = status.warning;
  vars['--color-danger-hover'] = darken(status.danger, 8);
  vars['--color-text-on-danger'] = onColor(status.danger);

  // Surface tokens (visual-mode dependent)
  if (visualMode === 'glass') {
    // Base tier is capped at the same legibility ceiling as elevated —
    // waves (24px) / silk / clouds (20px) authored values exceed it.
    const blurPx = capBlurPx(blurClassToPx(theme.effects.blur));
    vars['--surface-bg'] = glass.background;
    vars['--surface-border'] = glass.border;
    vars['--surface-bg-hover'] = glass.hoverBackground;
    vars['--surface-border-hover'] = glass.hoverBorder;
    vars['--surface-shadow'] = glass.shadow;
    vars['--surface-blur'] = `${blurPx}px`;
    vars['--surface-elevated-bg'] = glass.background;
    vars['--surface-elevated-blur'] = `${elevatedBlurPx(blurPx)}px`;
    vars['--surface-elevated-border'] = glass.border;
    vars['--surface-elevated-shadow'] = glass.shadow;
    vars['--surface-saturate'] = capSaturate(glass.saturate);
    vars['--surface-elevated-saturate'] = capSaturate(glass.elevatedSaturate);
    vars['--surface-inner-shadow'] = glass.innerShadow;
    vars['--surface-noise-opacity'] = String(glass.noiseOpacity);

    // Split-channel tokens — consumed by Tailwind opacity modifiers and the
    // `@supports not (backdrop-filter)` / reduced-transparency fallbacks in
    // index.css. Previously set imperatively by ThemeContext (invisible to
    // the token registry); emitted here so the completeness test pins them.
    const bgChannels = parseRgba(glass.background);
    const borderChannels = parseRgba(glass.border);
    vars['--surface-bg-rgb'] = bgChannels.rgb;
    vars['--surface-bg-alpha'] = String(bgChannels.alpha);
    vars['--surface-border-rgb'] = borderChannels.rgb;
    vars['--surface-border-alpha'] = String(borderChannels.alpha);
    vars['--surface-elevated-inner-shadow'] = boostInnerShadowAlpha(glass.innerShadow);
    vars['--surface-bottom-shadow'] =
      theme.colorMode === 'light'
        ? 'inset 0 -1px 0 rgba(0, 0, 0, 0.06)'
        : 'inset 0 -1px 0 rgba(0, 0, 0, 0.15)';

    // Overlay tier — the elevated tier FLATTENED over the page. A port card on
    // the workflow canvas floats over other nodes, so it cannot borrow the page
    // background for legibility the way a modal can; at 12% alpha the node
    // behind it reads straight through its text. This is the same colour the
    // user already sees when the elevated tier sits on the page, so it changes
    // nothing visually where the glass was already working — and it is the exact
    // composite the contrast audit measures text against (`elevated`), so no new
    // contrast obligation is introduced. The border is flattened over that fill
    // for the same reason.
    vars['--surface-overlay-bg'] = flattenOver(glass.background, colors.background);
    vars['--surface-overlay-border'] = flattenOver(glass.border, vars['--surface-overlay-bg']);
  } else {
    vars['--surface-bg'] = solid.background;
    vars['--surface-border'] = solid.border;
    vars['--surface-bg-hover'] = solid.hoverBackground;
    vars['--surface-border-hover'] = solid.hoverBorder;
    vars['--surface-shadow'] = solid.shadow;
    vars['--surface-blur'] = '0px';
    vars['--surface-elevated-bg'] = solid.background;
    vars['--surface-elevated-blur'] = '0px';
    vars['--surface-elevated-border'] = solid.border;
    vars['--surface-elevated-shadow'] = solid.shadow;
    vars['--surface-saturate'] = '100%';
    vars['--surface-elevated-saturate'] = '100%';
    vars['--surface-inner-shadow'] = 'inset 0 0 0 transparent';
    vars['--surface-noise-opacity'] = '0';

    // Split-channel tokens — opaque in solid mode.
    vars['--surface-bg-rgb'] = parseHex(solid.background);
    vars['--surface-bg-alpha'] = '1';
    vars['--surface-border-rgb'] = parseHex(solid.border);
    vars['--surface-border-alpha'] = '1';
    vars['--surface-elevated-inner-shadow'] = 'inset 0 0 0 transparent';
    vars['--surface-bottom-shadow'] = 'inset 0 0 0 transparent';

    // Overlay tier — already opaque in solid mode, so it IS the surface.
    vars['--surface-overlay-bg'] = solid.background;
    vars['--surface-overlay-border'] = solid.border;
  }

  // Card tokens
  vars['--card-background'] = card.background;
  vars['--card-border'] = card.border;
  vars['--card-hover-background'] = card.hoverBackground;
  vars['--card-hover-border'] = card.hoverBorder;
  vars['--card-footer-background'] = card.footerBackground;
  vars['--card-footer-border'] = card.footerBorder;
  vars['--card-media-background'] = card.mediaBackground;
  vars['--card-media-placeholder'] = card.mediaPlaceholder;
  vars['--card-media-icon'] = card.mediaIcon;
  vars['--card-badge-background'] = card.badgeBackground;
  vars['--card-badge-text'] = card.badgeText;
  vars['--card-selected-ring'] = card.selectedRing;

  // Card extension tokens (status chips, progress, action bar, metadata) —
  // derived from the palette, never hand-tuned per theme.
  Object.assign(vars, deriveCardExtensionTokens(status, colors, card, theme.colorMode));

  // Entity-view feature tokens (`--ev-*`) — selection ring, graph labels,
  // timeline marker ground, map pin ring, and the two annotation chips.
  // Measured against the surface tiers emitted just above, so glass-mode
  // translucency is accounted for rather than assumed away.
  Object.assign(
    vars,
    deriveFeatureTokens(
      colors,
      { surfaceBg: vars['--surface-bg'], elevatedBg: vars['--surface-elevated-bg'] },
      theme.colorMode
    )
  );

  // Identity INK (`--identity-*-ink`) — the paintable half of the raw/ink
  // split. The raw `--identity-*` hues stay mode-invariant in index.css and
  // never enter this resolver; only the ink is theme-derived, clamped against
  // the SAME resolved surface tier the feature tokens use just above so
  // derivation and gate agree on which tier actually renders.
  Object.assign(vars, deriveIdentityInkTokens(vars['--surface-bg'], colors.background));

  // Node settings panel: group cards, parameter boxes and their outlines.
  Object.assign(vars, deriveFieldPanelTokens(colors));

  // Entity gradient tokens
  vars['--entity-person-gradient-from'] = entity.personGradientFrom;
  vars['--entity-person-gradient-to'] = entity.personGradientTo;
  vars['--entity-org-gradient-from'] = entity.orgGradientFrom;
  vars['--entity-org-gradient-to'] = entity.orgGradientTo;
  vars['--entity-location-gradient-from'] = entity.locationGradientFrom;
  vars['--entity-location-gradient-to'] = entity.locationGradientTo;
  vars['--entity-interview-gradient-from'] = entity.interviewGradientFrom;
  vars['--entity-interview-gradient-to'] = entity.interviewGradientTo;
  vars['--entity-default-gradient-from'] = entity.defaultGradientFrom;
  vars['--entity-default-gradient-to'] = entity.defaultGradientTo;

  // Marker-colour tokens are deliberately NOT emitted as CSS variables. Omakase
  // draws marker bars on Konva, which cannot read a custom property, so a var
  // would have to be resolved back to a colour anyway; and a variable per token
  // per hue is ~95 entries, which would turn this file's hand-maintained
  // completeness invariant into noise. Consumers read `theme.markerPalette` and
  // resolve through `config/marker-colors.ts` instead.

  // Panel tokens
  vars['--panel-background'] = panel.background;
  vars['--panel-border'] = panel.border;
  vars['--panel-header-background'] = panel.headerBackground;
  vars['--panel-header-border'] = panel.headerBorder;
  vars['--panel-section-background'] = panel.sectionBackground;
  vars['--panel-section-border'] = panel.sectionBorder;
  vars['--panel-input-background'] = panel.inputBackground;
  vars['--panel-input-border'] = panel.inputBorder;

  // Data table tokens
  vars['--dt-row-selected-bg'] = dataTable.rowSelectedBg;
  vars['--dt-row-selected-hover-bg'] = dataTable.rowSelectedHoverBg;
  vars['--dt-row-hover-bg'] = dataTable.rowHoverBg;
  vars['--dt-header-bg'] = dataTable.headerBg;
  vars['--dt-group-bg'] = dataTable.groupBg;
  vars['--dt-group-hover-bg'] = dataTable.groupHoverBg;
  vars['--dt-group-expanded-bg'] = dataTable.groupExpandedBg;
  vars['--dt-sort-color'] = dataTable.sortColor;
  vars['--dt-focus-ring'] = dataTable.focusRing;
  vars['--dt-focus-ring-offset'] = dataTable.focusRingOffset;
  vars['--dt-resize-handle'] = dataTable.resizeHandle;
  vars['--dt-resize-handle-active'] = dataTable.resizeHandleActive;
  vars['--dt-border-subtle'] = dataTable.borderSubtle;
  vars['--dt-border-medium'] = dataTable.borderMedium;
  vars['--dt-text-primary'] = dataTable.textPrimary;
  vars['--dt-text-secondary'] = dataTable.textSecondary;
  vars['--dt-text-muted'] = dataTable.textMuted;
  vars['--dt-status-success-bg'] = dataTable.statusSuccessBg;
  vars['--dt-status-success-text'] = dataTable.statusSuccessText;
  vars['--dt-status-warning-bg'] = dataTable.statusWarningBg;
  vars['--dt-status-warning-text'] = dataTable.statusWarningText;
  vars['--dt-status-error-bg'] = dataTable.statusErrorBg;
  vars['--dt-status-error-text'] = dataTable.statusErrorText;
  vars['--dt-status-info-bg'] = dataTable.statusInfoBg;
  vars['--dt-status-info-text'] = dataTable.statusInfoText;
  vars['--dt-status-neutral-bg'] = dataTable.statusNeutralBg;
  vars['--dt-status-neutral-text'] = dataTable.statusNeutralText;

  // Workflow-canvas + drag tokens — previously static hex values in
  // index.css that never re-themed (near-invisible on light glass themes,
  // off-palette everywhere else). index.css keeps the aurora-dark fallbacks.
  vars['--wf-edge-color'] = hexToRgba(colors.textSecondary, 0.6);
  vars['--wf-node-header-bg'] = hexToRgba(colors.secondary, 0.12);
  vars['--wf-status-running-border'] = colors.primary;
  vars['--wf-status-running-ring'] = hexToRgba(colors.primary, 0.3);
  vars['--wf-status-running-bg'] = colors.primary;
  vars['--wf-status-success-border'] = status.success;
  vars['--wf-status-success-ring'] = hexToRgba(status.success, 0.3);
  vars['--wf-status-success-bg'] = status.success;
  vars['--wf-status-error-border'] = status.danger;
  vars['--wf-status-error-ring'] = hexToRgba(status.danger, 0.3);
  vars['--wf-status-error-bg'] = status.danger;
  // Selection box + minimap mask were static index.css values (indigo /
  // black) that never re-themed — off-palette on frost/obsidian/catppuccin.
  vars['--wf-selection-bg'] = hexToRgba(colors.primary, 0.08);
  vars['--wf-minimap-mask'] = hexToRgba(colors.background, 0.45);
  vars['--drag-handle-color'] = hexToRgba(colors.textSecondary, 0.4);
  vars['--drag-handle-hover-color'] = hexToRgba(colors.primary, 0.6);
  vars['--drag-placeholder-bg'] = hexToRgba(colors.primary, 0.2);
  vars['--drag-placeholder-border'] = hexToRgba(colors.primary, 0.5);

  // Typography tokens
  vars['--font-display'] = typography.displayFont;
  vars['--font-body'] = typography.bodyFont;
  vars['--font-heading-weight'] = String(typography.headingWeight);
  vars['--font-body-weight'] = String(typography.bodyWeight);
  vars['--font-heading-tracking'] = typography.headingTracking;
  vars['--font-body-tracking'] = typography.bodyTracking;

  // Derived/computed token overrides validated by applyTokenOverrides() —
  // the final emission step for keys with no structured ResolvedTheme field.
  if (theme.cssVarOverrides) {
    for (const [key, value] of Object.entries(theme.cssVarOverrides)) {
      vars[key] = value;
    }
  }

  // Reduce-effects post-processing — applied LAST so the user's
  // accessibility/performance choice wins over authored values and
  // overrides. The solid surface tier (picked at resolution time) already
  // zeroes blur/saturation/grain; this removes the remaining glow. Colors
  // and semantic tokens are intentionally untouched.
  if (theme.reduceEffects) {
    vars['--color-primary-glow'] = 'transparent';
  }

  return vars;
}

/**
 * Validate tokenOverride KEYS against the theme-owned token registry — the
 * complement of theme-management/api's validateTokenOverrides, which checks
 * VALUES. Editor UIs must block save when unknownKeys is non-empty; the
 * runtime (applyTokenOverrides) logs and ignores them defensively.
 */
export function validateTokenOverrideKeys(overrides: Record<string, string>): {
  validKeys: string[];
  unknownKeys: string[];
} {
  const validKeys: string[] = [];
  const unknownKeys: string[] = [];
  for (const key of Object.keys(overrides)) {
    if (THEME_TOKEN_KEYS.has(key)) {
      validKeys.push(key);
    } else {
      unknownKeys.push(key);
    }
  }
  return { validKeys, unknownKeys };
}

// DOM application

/**
 * Apply CSS variables to document root. Batched in requestAnimationFrame.
 */
export function applyThemeToDOM(cssVars: Record<string, string>, withTransition = false): void {
  requestAnimationFrame(() => {
    const root = document.documentElement;

    if (withTransition) {
      root.style.transition = 'background-color 200ms ease, color 200ms ease';
    }

    for (const [key, value] of Object.entries(cssVars)) {
      root.style.setProperty(key, value);
    }

    if (withTransition) {
      setTimeout(() => {
        root.style.transition = '';
      }, 250);
    }
  });
}

// Memoization cache

const resolutionCache = new Map<string, Record<string, string>>();

/** Memoized resolveToCSS — cache keyed by theme id + colorMode + visualMode */
export function resolveToCSSmemoized(theme: ResolvedTheme): Record<string, string> {
  // tokenOverrides are baked into the ResolvedTheme (fields +
  // cssVarOverrides), so id+modes alone would serve stale CSS after a
  // profile edit — fingerprint the resolved content instead.
  const cacheKey = `${theme.id}:${theme.colorMode}:${theme.visualMode}:${theme.reduceEffects}:${JSON.stringify(
    theme.colors
  )}:${JSON.stringify(theme.cssVarOverrides ?? {})}`;

  const cached = resolutionCache.get(cacheKey);
  if (cached) return cached;

  const result = resolveToCSS(theme);
  resolutionCache.set(cacheKey, result);
  return result;
}

/** Clear the resolution cache (call when theme definitions change) */
export function invalidateResolutionCache(): void {
  resolutionCache.clear();
}
