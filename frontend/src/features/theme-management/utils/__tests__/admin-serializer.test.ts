import { describe, it, expect } from 'vitest';
import {
  serializeToTokenOverrides,
  deserializeFromTokenOverrides,
  getBaseColors,
  getBaseGlass,
  getBaseTypography,
  type AdminEditorState,
} from '../admin-serializer';
import { builtInThemes } from '@/stores/themeStore';
import type { ColorMode } from '@/config/theme-types';

const auroraTheme = builtInThemes.aurora;

/** Create an editor state that exactly matches the base theme defaults */
function createMatchingEditorState(colorMode: ColorMode): AdminEditorState {
  const baseColors = getBaseColors(auroraTheme, colorMode);
  const baseGlass = getBaseGlass(auroraTheme, colorMode);
  const baseTypography = getBaseTypography(auroraTheme);

  return {
    name: 'Test Theme',
    description: 'A test theme',
    baseThemeId: 'aurora',
    backgroundPresetId: 'aurora-gradient',
    colors: { ...baseColors },
    glass: { ...baseGlass },
    typography: { ...baseTypography },
    tokenOverrides: {},
  };
}

describe('serializeToTokenOverrides', () => {
  it('returns empty record when editor state matches base theme exactly (dark)', () => {
    const state = createMatchingEditorState('dark');
    const result = serializeToTokenOverrides(state, auroraTheme, 'dark');
    expect(result).toEqual({});
  });

  it('returns empty record when editor state matches base theme exactly (light)', () => {
    const state = createMatchingEditorState('light');
    const result = serializeToTokenOverrides(state, auroraTheme, 'light');
    expect(result).toEqual({});
  });

  it('includes only changed color tokens', () => {
    const state = createMatchingEditorState('dark');
    state.colors.primary = '#ff0000';
    state.colors.accent = '#00ff00';

    const result = serializeToTokenOverrides(state, auroraTheme, 'dark');

    expect(result).toEqual({
      '--color-primary': '#ff0000',
      '--color-accent': '#00ff00',
    });
  });

  it('includes only changed glass tokens (real theme-owned variables)', () => {
    const state = createMatchingEditorState('dark');
    state.glass.blur = 14;
    state.glass.opacity = 0.5;

    const result = serializeToTokenOverrides(state, auroraTheme, 'dark');

    expect(result).toEqual({
      '--surface-blur': '14px',
      // opacity rides the alpha channel of --surface-bg; channels come from
      // aurora's authored dark glass base (rgba(17, 25, 40, 0.52))
      '--surface-bg': 'rgba(17, 25, 40, 0.5)',
    });
  });

  it('includes only changed typography tokens', () => {
    const state = createMatchingEditorState('dark');
    state.typography.displayFont = "'Roboto', sans-serif";
    state.typography.headingWeight = 800;

    const result = serializeToTokenOverrides(state, auroraTheme, 'dark');

    expect(result).toEqual({
      '--font-display': "'Roboto', sans-serif",
      '--font-heading-weight': '800',
    });
  });

  it('includes extra tokenOverrides that are not covered by structured fields', () => {
    const state = createMatchingEditorState('dark');
    state.tokenOverrides = {
      '--card-background': 'rgba(0, 0, 0, 0.5)',
      '--panel-border': '#333',
    };

    const result = serializeToTokenOverrides(state, auroraTheme, 'dark');

    expect(result).toEqual({
      '--card-background': 'rgba(0, 0, 0, 0.5)',
      '--panel-border': '#333',
    });
  });

  it('does not include tokenOverrides that overlap with structured CSS vars', () => {
    const state = createMatchingEditorState('dark');
    // This key is covered by COLOR_FIELD_TO_CSS, so it should be ignored
    // from tokenOverrides (the structured field comparison handles it)
    state.tokenOverrides = {
      '--color-primary': '#ff0000',
    };

    const result = serializeToTokenOverrides(state, auroraTheme, 'dark');

    // The structured colors match the base, so --color-primary should NOT appear
    expect(result).toEqual({});
  });

  it('combines changes from all sections and drops non-theme keys', () => {
    const state = createMatchingEditorState('light');
    state.colors.primary = '#123456';
    state.glass.saturation = 200;
    state.typography.bodyFont = "'Inter', sans-serif";
    // A known non-structured theme token passes through; an unknown one is dropped
    state.tokenOverrides = { '--card-selected-ring': '#ff00ff', '--custom-var': 'red' };

    const result = serializeToTokenOverrides(state, auroraTheme, 'light');

    expect(result).toEqual({
      '--color-primary': '#123456',
      '--surface-saturate': '200%',
      '--font-body': "'Inter', sans-serif",
      '--card-selected-ring': '#ff00ff',
    });
  });

  it('works with different built-in themes', () => {
    const neonTheme = builtInThemes.neon;
    const baseColors = getBaseColors(neonTheme, 'dark');
    const baseGlass = getBaseGlass(neonTheme, 'dark');
    const baseTypography = getBaseTypography(neonTheme);

    const state: AdminEditorState = {
      name: 'Neon Custom',
      description: 'Custom neon',
      baseThemeId: 'neon',
      backgroundPresetId: 'neon-gradient',
      colors: { ...baseColors },
      glass: { ...baseGlass },
      typography: { ...baseTypography },
      tokenOverrides: {},
    };

    // Matches exactly → empty
    expect(serializeToTokenOverrides(state, neonTheme, 'dark')).toEqual({});

    // Change one color
    state.colors.primary = '#aabbcc';
    const result = serializeToTokenOverrides(state, neonTheme, 'dark');
    expect(result).toEqual({ '--color-primary': '#aabbcc' });
  });
});

describe('deserializeFromTokenOverrides', () => {
  it('returns base theme defaults when tokenOverrides is empty (dark)', () => {
    const result = deserializeFromTokenOverrides({}, auroraTheme, 'dark');

    expect(result.colors).toEqual(getBaseColors(auroraTheme, 'dark'));
    expect(result.glass).toEqual(getBaseGlass(auroraTheme, 'dark'));
    expect(result.typography).toEqual(getBaseTypography(auroraTheme));
    expect(result.tokenOverrides).toEqual({});
  });

  it('returns base theme defaults when tokenOverrides is empty (light)', () => {
    const result = deserializeFromTokenOverrides({}, auroraTheme, 'light');

    expect(result.colors).toEqual(getBaseColors(auroraTheme, 'light'));
    expect(result.glass).toEqual(getBaseGlass(auroraTheme, 'light'));
    expect(result.typography).toEqual(getBaseTypography(auroraTheme));
    expect(result.tokenOverrides).toEqual({});
  });

  it('applies color overrides from tokenOverrides', () => {
    const overrides = {
      '--color-primary': '#ff0000',
      '--color-accent': '#00ff00',
    };

    const result = deserializeFromTokenOverrides(overrides, auroraTheme, 'dark');

    expect(result.colors.primary).toBe('#ff0000');
    expect(result.colors.accent).toBe('#00ff00');
    // Other colors should be base defaults
    const baseColors = getBaseColors(auroraTheme, 'dark');
    expect(result.colors.secondary).toBe(baseColors.secondary);
    expect(result.colors.background).toBe(baseColors.background);
  });

  it('applies glass overrides from tokenOverrides', () => {
    const overrides = {
      '--surface-blur': '14px',
      '--surface-bg': 'rgba(255, 255, 255, 0.5)',
    };

    const result = deserializeFromTokenOverrides(overrides, auroraTheme, 'dark');

    expect(result.glass.blur).toBe(14);
    expect(result.glass.opacity).toBe(0.5);
    // Other glass values should be base defaults
    const baseGlass = getBaseGlass(auroraTheme, 'dark');
    expect(result.glass.saturation).toBe(baseGlass.saturation);
    expect(result.glass.noiseOpacity).toBe(baseGlass.noiseOpacity);
  });

  it('applies typography overrides from tokenOverrides', () => {
    const overrides = {
      '--font-display': "'Roboto', sans-serif",
      '--font-heading-weight': '800',
    };

    const result = deserializeFromTokenOverrides(overrides, auroraTheme, 'dark');

    expect(result.typography.displayFont).toBe("'Roboto', sans-serif");
    expect(result.typography.headingWeight).toBe(800);
    // Other typography values should be base defaults
    const baseTypo = getBaseTypography(auroraTheme);
    expect(result.typography.bodyFont).toBe(baseTypo.bodyFont);
    expect(result.typography.bodyWeight).toBe(baseTypo.bodyWeight);
  });

  it('puts unmapped CSS variables into tokenOverrides', () => {
    const overrides = {
      '--card-background': 'rgba(0, 0, 0, 0.5)',
      '--panel-border': '#333',
    };

    const result = deserializeFromTokenOverrides(overrides, auroraTheme, 'dark');

    expect(result.tokenOverrides).toEqual({
      '--card-background': 'rgba(0, 0, 0, 0.5)',
      '--panel-border': '#333',
    });
  });

  it('sets sensible metadata defaults', () => {
    const result = deserializeFromTokenOverrides({}, auroraTheme, 'dark');

    expect(result.name).toBe('');
    expect(result.description).toBe('');
    expect(result.baseThemeId).toBe('aurora');
    expect(result.backgroundPresetId).toBe(auroraTheme.defaultBackground);
  });

  it('round-trips: deserialize(serialize(state)) ≡ state for serializable fields (dark)', () => {
    const state = createMatchingEditorState('dark');
    state.colors.primary = '#ff0000';
    state.glass.blur = 20;
    state.typography.displayFont = "'Roboto', sans-serif";
    state.tokenOverrides = { '--card-selected-ring': '#ff00ff' };

    const serialized = serializeToTokenOverrides(state, auroraTheme, 'dark');
    const deserialized = deserializeFromTokenOverrides(serialized, auroraTheme, 'dark');

    expect(deserialized.colors).toEqual(state.colors);
    expect(deserialized.glass).toEqual(state.glass);
    expect(deserialized.typography).toEqual(state.typography);
    expect(deserialized.tokenOverrides).toEqual(state.tokenOverrides);
  });

  it('round-trips: deserialize(serialize(state)) ≡ state for serializable fields (light)', () => {
    const state = createMatchingEditorState('light');
    state.colors.secondary = '#abcdef';
    state.glass.saturation = 200;
    state.typography.bodyWeight = 500;
    state.tokenOverrides = { '--panel-header-background': '#111111' };

    const serialized = serializeToTokenOverrides(state, auroraTheme, 'light');
    const deserialized = deserializeFromTokenOverrides(serialized, auroraTheme, 'light');

    expect(deserialized.colors).toEqual(state.colors);
    expect(deserialized.glass).toEqual(state.glass);
    expect(deserialized.typography).toEqual(state.typography);
    expect(deserialized.tokenOverrides).toEqual(state.tokenOverrides);
  });

  it('round-trips with no changes produces base defaults', () => {
    const state = createMatchingEditorState('dark');

    const serialized = serializeToTokenOverrides(state, auroraTheme, 'dark');
    expect(serialized).toEqual({});

    const deserialized = deserializeFromTokenOverrides(serialized, auroraTheme, 'dark');

    expect(deserialized.colors).toEqual(state.colors);
    expect(deserialized.glass).toEqual(state.glass);
    expect(deserialized.typography).toEqual(state.typography);
    expect(deserialized.tokenOverrides).toEqual({});
  });

  it('works with different built-in themes', () => {
    const neonTheme = builtInThemes.neon;
    const overrides = { '--color-primary': '#aabbcc' };

    const result = deserializeFromTokenOverrides(overrides, neonTheme, 'dark');

    expect(result.colors.primary).toBe('#aabbcc');
    expect(result.baseThemeId).toBe('neon');
    // Non-overridden colors should match neon base
    const neonBaseColors = getBaseColors(neonTheme, 'dark');
    expect(result.colors.secondary).toBe(neonBaseColors.secondary);
  });
});

// Property-Based Tests — Serialization Round-Trip

import fc from 'fast-check';
import {
  COLOR_FIELD_TO_CSS,
  GLASS_FIELD_TO_CSS,
  TYPOGRAPHY_FIELD_TO_CSS,
} from '../admin-serializer';

/** Generate a valid 6-digit hex color string */
const arbHexColor = fc
  .integer({ min: 0, max: 0xffffff })
  .map((n) => `#${n.toString(16).padStart(6, '0')}`);

/** Generate AdminEditorState.colors with valid hex values */
const arbColors = fc.record({
  primary: arbHexColor,
  secondary: arbHexColor,
  accent: arbHexColor,
  background: arbHexColor,
  surface: arbHexColor,
  border: arbHexColor,
  text: arbHexColor,
  textSecondary: arbHexColor,
});

/** Generate AdminEditorState.glass with reasonable numeric ranges */
const arbGlass = fc.record({
  blur: fc.integer({ min: 0, max: 100 }),
  saturation: fc.integer({ min: 0, max: 500 }),
  noiseOpacity: fc.double({ min: 0, max: 1, noNaN: true }),
  opacity: fc.double({ min: 0, max: 1, noNaN: true }),
});

/** Generate a font family string */
const arbFontFamily = fc.constantFrom(
  "'Inter', sans-serif",
  "'Roboto', sans-serif",
  "'Fira Code', monospace",
  "'Playfair Display', serif",
  'system-ui, sans-serif'
);

/** Generate AdminEditorState.typography */
const arbTypography = fc.record({
  displayFont: arbFontFamily,
  bodyFont: arbFontFamily,
  headingWeight: fc.constantFrom(100, 200, 300, 400, 500, 600, 700, 800, 900),
  bodyWeight: fc.constantFrom(100, 200, 300, 400, 500, 600, 700, 800, 900),
});

/** CSS variable names covered by structured fields (excluded from extra overrides) */
const coveredCssVars = new Set([
  ...Object.values(COLOR_FIELD_TO_CSS),
  ...Object.values(GLASS_FIELD_TO_CSS),
  ...Object.values(TYPOGRAPHY_FIELD_TO_CSS),
]);

/** Generate extra tokenOverrides that don't collide with structured CSS vars */
const arbExtraTokenOverrides = fc
  .array(
    fc.tuple(
      fc.constantFrom(
        '--card-background',
        '--panel-border',
        '--card-selected-ring',
        '--dt-sort-color',
        '--dt-row-hover-bg'
      ),
      arbHexColor
    ),
    { minLength: 0, maxLength: 3 }
  )
  .map((pairs) => Object.fromEntries(pairs.filter(([k]) => !coveredCssVars.has(k))));

/** Generate a full AdminEditorState */
const arbAdminEditorState = fc
  .record({
    colors: arbColors,
    glass: arbGlass,
    typography: arbTypography,
    tokenOverrides: arbExtraTokenOverrides,
  })
  .map(({ colors, glass, typography, tokenOverrides }): AdminEditorState => ({
    name: 'Generated Theme',
    description: 'Property test generated',
    baseThemeId: 'aurora',
    backgroundPresetId: 'aurora-gradient',
    colors,
    glass,
    typography,
    tokenOverrides,
  }));

/** Color mode arbitrary */
const arbColorMode = fc.constantFrom<ColorMode>('light', 'dark');

// Property-Based Tests — Delta Encoding Correctness

/** Reverse mapping: CSS variable → base theme default value (as string) */
function getBaseDefaultForCssVar(
  cssVar: string,
  baseTheme: typeof auroraTheme,
  colorMode: ColorMode
): string | undefined {
  const baseColors = getBaseColors(baseTheme, colorMode);
  const baseGlass = getBaseGlass(baseTheme, colorMode);
  const baseTypography = getBaseTypography(baseTheme);

  // Check color fields
  for (const [field, css] of Object.entries(COLOR_FIELD_TO_CSS)) {
    if (css === cssVar) {
      return baseColors[field as keyof typeof baseColors];
    }
  }

  // Check glass fields
  for (const [field, css] of Object.entries(GLASS_FIELD_TO_CSS)) {
    if (css === cssVar) {
      return String(baseGlass[field as keyof typeof baseGlass]);
    }
  }

  // Check typography fields
  for (const [field, css] of Object.entries(TYPOGRAPHY_FIELD_TO_CSS)) {
    if (css === cssVar) {
      return String(baseTypography[field as keyof typeof baseTypography]);
    }
  }

  // Not a structured field — it's an extra tokenOverride (no base default)
  return undefined;
}

describe('Serializer delta encoding', () => {
  it('every key in the serializer output differs from the base theme default', () => {
    fc.assert(
      fc.property(arbAdminEditorState, arbColorMode, (state, colorMode) => {
        const output = serializeToTokenOverrides(state, auroraTheme, colorMode);

        for (const [cssVar, value] of Object.entries(output)) {
          const baseDefault = getBaseDefaultForCssVar(cssVar, auroraTheme, colorMode);

          if (baseDefault !== undefined) {
            // Structured field: output value MUST differ from base default
            expect(value).not.toBe(baseDefault);
          }
          // If baseDefault is undefined, it's an extra tokenOverride (pass-through),
          // which is always a valid non-redundant entry.
        }
      }),
      { numRuns: 200 }
    );
  });

  it('output contains no redundant entries across neon theme', () => {
    const neonTheme = builtInThemes.neon;

    const arbNeonState = fc
      .record({
        colors: arbColors,
        glass: arbGlass,
        typography: arbTypography,
        tokenOverrides: arbExtraTokenOverrides,
      })
      .map(({ colors, glass, typography, tokenOverrides }): AdminEditorState => ({
        name: 'Neon Generated',
        description: 'Property test neon',
        baseThemeId: 'neon',
        backgroundPresetId: 'neon-gradient',
        colors,
        glass,
        typography,
        tokenOverrides,
      }));

    fc.assert(
      fc.property(arbNeonState, arbColorMode, (state, colorMode) => {
        const output = serializeToTokenOverrides(state, neonTheme, colorMode);

        for (const [cssVar, value] of Object.entries(output)) {
          const baseDefault = getBaseDefaultForCssVar(cssVar, neonTheme, colorMode);

          if (baseDefault !== undefined) {
            expect(value).not.toBe(baseDefault);
          }
        }
      }),
      { numRuns: 200 }
    );
  });
});

describe('Serialization round-trip', () => {
  it('deserialize(serialize(state)) ≡ state for colors, glass, typography, and tokenOverrides across aurora theme', () => {
    fc.assert(
      fc.property(arbAdminEditorState, arbColorMode, (state, colorMode) => {
        const serialized = serializeToTokenOverrides(state, auroraTheme, colorMode);
        const deserialized = deserializeFromTokenOverrides(serialized, auroraTheme, colorMode);

        expect(deserialized.colors).toEqual(state.colors);
        expect(deserialized.glass).toEqual(state.glass);
        expect(deserialized.typography).toEqual(state.typography);
        expect(deserialized.tokenOverrides).toEqual(state.tokenOverrides);
      }),
      { numRuns: 200 }
    );
  });

  it('deserialize(serialize(state)) ≡ state for neon theme across both modes', () => {
    const neonTheme = builtInThemes.neon;

    const arbNeonState = fc
      .record({
        colors: arbColors,
        glass: arbGlass,
        typography: arbTypography,
        tokenOverrides: arbExtraTokenOverrides,
      })
      .map(({ colors, glass, typography, tokenOverrides }): AdminEditorState => ({
        name: 'Neon Generated',
        description: 'Property test neon',
        baseThemeId: 'neon',
        backgroundPresetId: 'neon-gradient',
        colors,
        glass,
        typography,
        tokenOverrides,
      }));

    fc.assert(
      fc.property(arbNeonState, arbColorMode, (state, colorMode) => {
        const serialized = serializeToTokenOverrides(state, neonTheme, colorMode);
        const deserialized = deserializeFromTokenOverrides(serialized, neonTheme, colorMode);

        expect(deserialized.colors).toEqual(state.colors);
        expect(deserialized.glass).toEqual(state.glass);
        expect(deserialized.typography).toEqual(state.typography);
        expect(deserialized.tokenOverrides).toEqual(state.tokenOverrides);
      }),
      { numRuns: 200 }
    );
  });
});
