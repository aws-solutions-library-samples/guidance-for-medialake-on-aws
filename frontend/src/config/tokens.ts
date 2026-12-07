/**
 * Split-channel token system for surface styling.
 *
 * Separates color channels from alpha so Tailwind v4 opacity
 * modifier syntax works correctly with theme colors.
 */

import type { ThemeConfig, ThemeMode } from './themes';

// Types

export type VisualMode = 'glass' | 'solid';

export interface SurfaceTokens {
  bgRgb: string; // e.g. '255 255 255'
  bgAlpha: number; // e.g. 0.12
  blur: string; // e.g. '12px'
  borderRgb: string; // e.g. '255 255 255'
  borderAlpha: number; // e.g. 0.25
  shadowRgb: string; // e.g. '0 0 0'
  shadowAlpha: number; // e.g. 0.25
  hoverBgAlpha: number;
  hoverBorderAlpha: number;
}

// Stronger blur/opacity for modals, drawers — inherits all SurfaceTokens
export type ElevatedSurfaceTokens = SurfaceTokens;

export type TokenTier = 'primitive' | 'semantic' | 'component';

// Blur mapping

/** Tailwind backdrop-blur suffix → px radius (Tailwind default scale). */
const BLUR_CLASS_PX: Record<string, number> = {
  none: 0,
  xs: 2,
  sm: 8,
  md: 12,
  lg: 16,
  xl: 20,
  '2xl': 24,
  '3xl': 32,
};

/**
 * Resolve a theme's `effects.blur` class (e.g. `'backdrop-blur-2xl'`) to a px
 * value so per-theme blur is honored by the surface system instead of a
 * hardcoded 12px. Unknown values fall back to 12px.
 */
export function blurClassToPx(blurClass: string): number {
  const suffix = blurClass.replace(/^backdrop-blur-?/, '');
  if (suffix === '') return 8; // bare `backdrop-blur`
  return BLUR_CLASS_PX[suffix] ?? 12;
}

/**
 * Blur ceiling for ALL glass tiers — beyond ~16px, backdrop legibility
 * degrades (glassmorphism legibility threshold). Applies to the base tier
 * (waves 24px, silk/clouds 20px authored values) and the elevated tier
 * alike, without touching per-theme definitions.
 */
export const BLUR_MAX_PX = 16;

/** Clamp any tier's blur radius to the legibility ceiling. */
export function capBlurPx(px: number): number {
  return Math.min(px, BLUR_MAX_PX);
}

/** Elevated surfaces (modals, drawers) blur slightly more than base surfaces. */
export function elevatedBlurPx(basePx: number): number {
  return basePx === 0 ? 0 : Math.min(basePx + 4, BLUR_MAX_PX);
}

// Parsing helpers

const RGBA_RE = /^rgba?\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*(?:,\s*([\d.]+))?\s*\)$/;

/**
 * Parse an `rgba(R, G, B, A)` or `rgb(R, G, B)` string into split channels.
 *
 * @returns `{ rgb, alpha }` where `rgb` is space-separated channels.
 *          Returns a safe default (`{ rgb: '0 0 0', alpha: 0 }`) for invalid input.
 */
export function parseRgba(rgbaString: string): { rgb: string; alpha: number } {
  const match = RGBA_RE.exec(rgbaString.trim());

  if (!match) {
    return { rgb: '0 0 0', alpha: 0 };
  }

  const r = Number(match[1]);
  const g = Number(match[2]);
  const b = Number(match[3]);
  const a = match[4] !== undefined ? Number(match[4]) : 1;

  return { rgb: `${r} ${g} ${b}`, alpha: a };
}

/**
 * Parse a 6-digit hex color string into space-separated RGB channels.
 *
 * @example parseHex('#1e293b') // '30 41 59'
 * @returns Space-separated RGB string, or `'0 0 0'` for invalid input.
 */
export function parseHex(hexString: string): string {
  const hex = hexString.replace(/^#/, '');

  if (hex.length !== 6 || !/^[0-9a-fA-F]{6}$/.test(hex)) {
    return '0 0 0';
  }

  const r = parseInt(hex.slice(0, 2), 16);
  const g = parseInt(hex.slice(2, 4), 16);
  const b = parseInt(hex.slice(4, 6), 16);

  return `${r} ${g} ${b}`;
}

// Token resolution

/**
 * Maps theme + mode + visualMode → SurfaceTokens.
 *
 * - Glass mode: uses `theme.glass[mode]` config — bgAlpha < 1, blur non-zero.
 * - Solid mode: uses `theme.solid[mode]` config — bgAlpha === 1, blur === '0px',
 *   borderAlpha === 1.
 *
 * Works for all 24 combinations (6 themes × 2 modes × 2 visual modes).
 */
export function resolveSurfaceTokens(
  theme: ThemeConfig,
  mode: ThemeMode,
  visualMode: VisualMode
): SurfaceTokens {
  if (visualMode === 'glass') {
    return resolveGlassTokens(theme, mode);
  }

  return resolveSolidTokens(theme, mode);
}

// Internal helpers

function resolveGlassTokens(theme: ThemeConfig, mode: ThemeMode): SurfaceTokens {
  const glass = theme.glass[mode];

  const bg = parseRgba(glass.background);
  const border = parseRgba(glass.border);
  const shadow = parseRgba(glass.shadow);
  const hoverBg = parseRgba(glass.hoverBackground);
  const hoverBorder = parseRgba(glass.hoverBorder);

  return {
    bgRgb: bg.rgb,
    bgAlpha: bg.alpha,
    blur: `${capBlurPx(blurClassToPx(theme.effects.blur))}px`,
    borderRgb: border.rgb,
    borderAlpha: border.alpha,
    shadowRgb: shadow.rgb,
    shadowAlpha: shadow.alpha,
    hoverBgAlpha: hoverBg.alpha,
    hoverBorderAlpha: hoverBorder.alpha,
  };
}

function resolveSolidTokens(theme: ThemeConfig, mode: ThemeMode): SurfaceTokens {
  const solid = theme.solid[mode];
  const bgRgb = parseHex(solid.background);
  const borderRgb = parseHex(solid.border);
  const shadowParsed = parseRgba(solid.shadow);

  return {
    bgRgb,
    bgAlpha: 1,
    blur: '0px',
    borderRgb,
    borderAlpha: 1,
    shadowRgb: shadowParsed.rgb,
    shadowAlpha: shadowParsed.alpha,
    hoverBgAlpha: 1,
    hoverBorderAlpha: 1,
  };
}
