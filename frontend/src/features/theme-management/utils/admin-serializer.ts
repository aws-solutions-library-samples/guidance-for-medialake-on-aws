/**
 * Admin editor state serialization utilities.
 *
 * Converts between the structured `AdminEditorState` used by the editor UI
 * and the flat `Record<string, string>` token overrides persisted to the backend.
 *
 * Uses delta encoding: only tokens that differ from the base theme defaults
 * are included in the serialized output.
 */

import type { BuiltInTheme, ColorMode } from '@/config/theme-types';
import { blurClassToPx, capBlurPx } from '@/config/tokens';
import { THEME_TOKEN_KEYS } from '@/config/theme-tokens';

// AdminEditorState — internal working state for the admin theme editor

export interface AdminEditorState {
  name: string;
  description: string;
  baseThemeId: string;
  backgroundPresetId: string;
  colors: {
    primary: string;
    secondary: string;
    accent: string;
    background: string;
    surface: string;
    border: string;
    text: string;
    textSecondary: string;
  };
  glass: {
    blur: number;
    saturation: number;
    noiseOpacity: number;
    opacity: number;
  };
  typography: {
    displayFont: string;
    bodyFont: string;
    headingWeight: number;
    bodyWeight: number;
  };
  tokenOverrides: Record<string, string>;
}

// Field-to-CSS-variable mappings

/** Maps AdminEditorState.colors keys to CSS variable names */
export const COLOR_FIELD_TO_CSS: Record<keyof AdminEditorState['colors'], string> = {
  primary: '--color-primary',
  secondary: '--color-secondary',
  accent: '--color-accent',
  background: '--color-background',
  surface: '--color-surface',
  border: '--color-border',
  text: '--color-text',
  textSecondary: '--color-text-secondary',
};

/**
 * Maps AdminEditorState.glass keys to REAL theme-owned CSS variables (the
 * previous `--glass-*` names existed nowhere in the token registry, so
 * those overrides were persisted but read by nothing).
 * `opacity` has no dedicated token — it serializes through the alpha
 * channel of `--surface-bg` (see serialize/deserialize below).
 */
export const GLASS_FIELD_TO_CSS: Record<
  Exclude<keyof AdminEditorState['glass'], 'opacity'>,
  string
> = {
  blur: '--surface-blur',
  saturation: '--surface-saturate',
  noiseOpacity: '--surface-noise-opacity',
};

/** Maps AdminEditorState.typography keys to CSS variable names */
export const TYPOGRAPHY_FIELD_TO_CSS: Record<keyof AdminEditorState['typography'], string> = {
  displayFont: '--font-display',
  bodyFont: '--font-body',
  headingWeight: '--font-heading-weight',
  bodyWeight: '--font-body-weight',
};

// Helpers to extract base theme defaults for comparison

export function getBaseColors(
  baseTheme: BuiltInTheme,
  colorMode: ColorMode
): AdminEditorState['colors'] {
  const c = baseTheme.colors[colorMode];
  return {
    primary: c.primary,
    secondary: c.secondary,
    accent: c.accent,
    background: c.background,
    surface: c.surface,
    border: c.border,
    text: c.text,
    textSecondary: c.textSecondary,
  };
}

export function getBaseGlass(
  baseTheme: BuiltInTheme,
  colorMode: ColorMode
): AdminEditorState['glass'] {
  const g = baseTheme.glass[colorMode];
  return {
    // Per-theme blur, capped at the legibility ceiling — matches resolveToCSS
    blur: capBlurPx(blurClassToPx(baseTheme.effects.blur)),
    saturation: parseFloat(g.saturate.replace('%', '')),
    noiseOpacity: g.noiseOpacity,
    opacity: g.opacity,
  };
}

/** Parse the rgb channels of an `rgba(r, g, b, a)` string. */
function rgbChannels(rgba: string): string {
  const match = /rgba?\(\s*([\d]+)\s*,\s*([\d]+)\s*,\s*([\d]+)/.exec(rgba);
  return match ? `${match[1]}, ${match[2]}, ${match[3]}` : '255, 255, 255';
}

/** Parse the alpha channel of an `rgba(...)` string (1 when absent). */
function rgbaAlpha(rgba: string): number {
  // rgba(r, g, b, a) — take the 4th comma-separated component; Number()
  // handles plain decimals and scientific notation alike.
  const inner = /rgba?\(([^)]*)\)/.exec(rgba.trim())?.[1];
  if (!inner) return 1;
  const parts = inner.split(',').map((p) => p.trim());
  if (parts.length < 4) return 1;
  const alpha = Number(parts[3]);
  return Number.isNaN(alpha) ? 1 : alpha;
}

export function getBaseTypography(baseTheme: BuiltInTheme): AdminEditorState['typography'] {
  return {
    displayFont: baseTheme.typography.displayFont,
    bodyFont: baseTheme.typography.bodyFont,
    headingWeight: baseTheme.typography.headingWeight,
    bodyWeight: baseTheme.typography.bodyWeight,
  };
}

// serializeToTokenOverrides

/**
 * Serialize an `AdminEditorState` to a flat `Record<string, string>` of
 * CSS variable overrides. Only tokens that differ from the base theme
 * defaults are included (delta encoding).
 *
 * Returns an empty record when the editor state matches the base theme exactly.
 */
export function serializeToTokenOverrides(
  editorState: AdminEditorState,
  baseTheme: BuiltInTheme,
  colorMode: ColorMode
): Record<string, string> {
  const result: Record<string, string> = {};

  const baseColors = getBaseColors(baseTheme, colorMode);
  for (const [field, cssVar] of Object.entries(COLOR_FIELD_TO_CSS)) {
    const key = field as keyof AdminEditorState['colors'];
    const editorValue = editorState.colors[key];
    const baseValue = baseColors[key];
    if (editorValue !== baseValue) {
      result[cssVar] = editorValue;
    }
  }

  const baseGlass = getBaseGlass(baseTheme, colorMode);
  if (editorState.glass.blur !== baseGlass.blur) {
    result[GLASS_FIELD_TO_CSS.blur] = `${editorState.glass.blur}px`;
  }
  if (editorState.glass.saturation !== baseGlass.saturation) {
    result[GLASS_FIELD_TO_CSS.saturation] = `${editorState.glass.saturation}%`;
  }
  if (editorState.glass.noiseOpacity !== baseGlass.noiseOpacity) {
    result[GLASS_FIELD_TO_CSS.noiseOpacity] = String(editorState.glass.noiseOpacity);
  }
  // Opacity rides the alpha channel of --surface-bg (no dedicated token).
  if (editorState.glass.opacity !== baseGlass.opacity) {
    const channels = rgbChannels(baseTheme.glass[colorMode].background);
    result['--surface-bg'] = `rgba(${channels}, ${editorState.glass.opacity})`;
  }

  const baseTypography = getBaseTypography(baseTheme);
  for (const [field, cssVar] of Object.entries(TYPOGRAPHY_FIELD_TO_CSS)) {
    const key = field as keyof AdminEditorState['typography'];
    const editorValue = editorState.typography[key];
    const baseValue = baseTypography[key];
    if (String(editorValue) !== String(baseValue)) {
      result[cssVar] = String(editorValue);
    }
  }

  // --- Extra tokenOverrides (pass-through, theme-owned keys only) ---
  // Any additional overrides in the editor state that don't map to the
  // structured fields are included — but never keys the theme system does
  // not own (those would be persisted and read by nothing).
  const coveredCssVars = new Set([
    ...Object.values(COLOR_FIELD_TO_CSS),
    ...Object.values(GLASS_FIELD_TO_CSS),
    ...Object.values(TYPOGRAPHY_FIELD_TO_CSS),
    '--surface-bg',
  ]);
  for (const [key, value] of Object.entries(editorState.tokenOverrides)) {
    if (!coveredCssVars.has(key) && THEME_TOKEN_KEYS.has(key)) {
      result[key] = value;
    }
  }

  return result;
}

// Reverse mappings (CSS variable → field name)

const CSS_TO_COLOR_FIELD: Record<string, keyof AdminEditorState['colors']> = Object.fromEntries(
  Object.entries(COLOR_FIELD_TO_CSS).map(([field, css]) => [
    css,
    field as keyof AdminEditorState['colors'],
  ])
) as Record<string, keyof AdminEditorState['colors']>;

const CSS_TO_GLASS_FIELD: Record<string, keyof AdminEditorState['glass']> = Object.fromEntries(
  Object.entries(GLASS_FIELD_TO_CSS).map(([field, css]) => [
    css,
    field as keyof AdminEditorState['glass'],
  ])
) as Record<string, keyof AdminEditorState['glass']>;

const CSS_TO_TYPOGRAPHY_FIELD: Record<string, keyof AdminEditorState['typography']> =
  Object.fromEntries(
    Object.entries(TYPOGRAPHY_FIELD_TO_CSS).map(([field, css]) => [
      css,
      field as keyof AdminEditorState['typography'],
    ])
  ) as Record<string, keyof AdminEditorState['typography']>;

// deserializeFromTokenOverrides

/**
 * Hydrate a fully populated `AdminEditorState` from flat token overrides
 * and base theme defaults.
 *
 * Missing keys in `tokenOverrides` are filled from the base theme.
 * Extra keys that don't map to structured fields are placed in
 * `tokenOverrides` on the returned state.
 *
 * Round-trip property:
 *   `deserializeFromTokenOverrides(serializeToTokenOverrides(state, base, mode), base, mode)`
 *   produces an equivalent state (for the serializable fields).
 */
export function deserializeFromTokenOverrides(
  tokenOverrides: Record<string, string>,
  baseTheme: BuiltInTheme,
  colorMode: ColorMode
): AdminEditorState {
  // Start with base theme defaults
  const colors: AdminEditorState['colors'] = { ...getBaseColors(baseTheme, colorMode) };
  const glass: AdminEditorState['glass'] = { ...getBaseGlass(baseTheme, colorMode) };
  const typography: AdminEditorState['typography'] = { ...getBaseTypography(baseTheme) };
  const extraOverrides: Record<string, string> = {};

  // Apply overrides by reversing the CSS variable mapping
  for (const [cssVar, value] of Object.entries(tokenOverrides)) {
    // Glass opacity rides the alpha channel of --surface-bg
    if (cssVar === '--surface-bg') {
      glass.opacity = rgbaAlpha(value);
      continue;
    }

    const colorField = CSS_TO_COLOR_FIELD[cssVar];
    if (colorField !== undefined) {
      (colors as Record<string, string>)[colorField] = value;
      continue;
    }

    const glassField = CSS_TO_GLASS_FIELD[cssVar];
    if (glassField !== undefined) {
      // Values carry units ('12px', '160%'); parseFloat strips them.
      (glass as Record<string, number>)[glassField] = Number.parseFloat(value);
      continue;
    }

    const typographyField = CSS_TO_TYPOGRAPHY_FIELD[cssVar];
    if (typographyField !== undefined) {
      if (typographyField === 'headingWeight' || typographyField === 'bodyWeight') {
        (typography as Record<string, string | number>)[typographyField] = Number(value);
      } else {
        (typography as Record<string, string | number>)[typographyField] = value;
      }
      continue;
    }

    // Not a structured field — pass through as extra override
    extraOverrides[cssVar] = value;
  }

  return {
    name: '',
    description: '',
    baseThemeId: baseTheme.id,
    backgroundPresetId: baseTheme.defaultBackground,
    colors,
    glass,
    typography,
    tokenOverrides: extraOverrides,
  };
}
