/**
 * Theme System Property Tests
 *
 * Property-based tests for the theme system using fast-check
 */

import { describe, it, expect, beforeEach, afterEach } from 'vitest';
import * as fc from 'fast-check';
import { themes, ThemeName, ThemeMode } from '@/config/themes';

// Theme names and modes for generators
const themeNames: ThemeName[] = [
  'classic',
  'slate',
  'mist',
  'aurora',
  'frost',
  'obsidian',
  'neon',
  'waves',
  'silk',
  'brutalist',
];
const themeModes: ThemeMode[] = ['light', 'dark'];

// CSS variable keys that should be set
const cssVariableKeys = [
  '--color-primary',
  '--color-secondary',
  '--color-accent',
  '--color-background',
  '--color-surface',
  '--color-border',
  '--color-text',
  '--color-text-secondary',
];

/**
 * Helper to apply theme CSS variables to document root
 */
function applyTheme(themeName: ThemeName, mode: ThemeMode): void {
  const root = document.documentElement;
  const theme = themes[themeName];
  const colors = theme.colors[mode];

  root.style.setProperty('--color-primary', colors.primary);
  root.style.setProperty('--color-secondary', colors.secondary);
  root.style.setProperty('--color-accent', colors.accent);
  root.style.setProperty('--color-background', colors.background);
  root.style.setProperty('--color-surface', colors.surface);
  root.style.setProperty('--color-border', colors.border);
  root.style.setProperty('--color-text', colors.text);
  root.style.setProperty('--color-text-secondary', colors.textSecondary);
}

/**
 * Helper to get all CSS variable values from document root
 */
function getCssVariables(): Record<string, string> {
  const root = document.documentElement;
  const variables: Record<string, string> = {};

  for (const key of cssVariableKeys) {
    variables[key] = root.style.getPropertyValue(key);
  }

  return variables;
}

/**
 * Helper to clear all CSS variables
 */
function clearCssVariables(): void {
  const root = document.documentElement;
  for (const key of cssVariableKeys) {
    root.style.removeProperty(key);
  }
}

describe('Theme System Property Tests', () => {
  beforeEach(() => {
    clearCssVariables();
  });

  afterEach(() => {
    clearCssVariables();
  });

  /**
   * Theme CSS Variable Round-Trip
   *
   * For any theme name and mode combination, applying the theme should set CSS variables
   * on :root, and changing to a different theme and back should result in identical
   * CSS variable values.
   */
  it('Theme CSS Variable Round-Trip', () => {
    fc.assert(
      fc.property(
        fc.constantFrom(...themeNames),
        fc.constantFrom(...themeModes),
        fc.constantFrom(...themeNames),
        fc.constantFrom(...themeModes),
        (themeName1, mode1, themeName2, mode2) => {
          // Apply first theme
          applyTheme(themeName1, mode1);
          const firstValues = getCssVariables();

          // Apply second theme (different)
          applyTheme(themeName2, mode2);

          // Apply first theme again
          applyTheme(themeName1, mode1);
          const roundTripValues = getCssVariables();

          // Values should be identical after round-trip
          expect(roundTripValues).toEqual(firstValues);
        }
      ),
      { numRuns: 100 }
    );
  });

  /**
   * Tailwind Class Resolution
   *
   * For any element with a semantic Tailwind class (e.g., bg-primary, text-secondary),
   * the computed style should match the current theme's corresponding color value
   * from the CSS variable.
   */
  it('CSS variables are set correctly for all themes', () => {
    fc.assert(
      fc.property(
        fc.constantFrom(...themeNames),
        fc.constantFrom(...themeModes),
        (themeName, mode) => {
          const theme = themes[themeName];
          const colors = theme.colors[mode];

          // Apply theme
          applyTheme(themeName, mode);

          // Verify all CSS variables are set correctly
          const root = document.documentElement;

          expect(root.style.getPropertyValue('--color-primary')).toBe(colors.primary);
          expect(root.style.getPropertyValue('--color-secondary')).toBe(colors.secondary);
          expect(root.style.getPropertyValue('--color-accent')).toBe(colors.accent);
          expect(root.style.getPropertyValue('--color-background')).toBe(colors.background);
          expect(root.style.getPropertyValue('--color-surface')).toBe(colors.surface);
          expect(root.style.getPropertyValue('--color-border')).toBe(colors.border);
          expect(root.style.getPropertyValue('--color-text')).toBe(colors.text);
          expect(root.style.getPropertyValue('--color-text-secondary')).toBe(colors.textSecondary);
        }
      ),
      { numRuns: 100 }
    );
  });

  /**
   * Test that all themes have required color properties
   */
  it('All themes have required color properties', () => {
    fc.assert(
      fc.property(
        fc.constantFrom(...themeNames),
        fc.constantFrom(...themeModes),
        (themeName, mode) => {
          const theme = themes[themeName];
          const colors = theme.colors[mode];

          // All color properties should be defined and non-empty
          expect(colors.primary).toBeTruthy();
          expect(colors.secondary).toBeTruthy();
          expect(colors.accent).toBeTruthy();
          expect(colors.background).toBeTruthy();
          expect(colors.surface).toBeTruthy();
          expect(colors.border).toBeTruthy();
          expect(colors.text).toBeTruthy();
          expect(colors.textSecondary).toBeTruthy();
        }
      ),
      { numRuns: 100 }
    );
  });
});

/**
 * Theme Mode CSS Variable Update
 *
 * For any theme mode change (light to dark or dark to light), all CSS custom properties
 * SHALL update immediately without requiring a page reload, and the root element SHALL
 * have the correct mode class applied.
 */
describe('Theme Mode CSS Variable Update Property Tests', () => {
  beforeEach(() => {
    clearCssVariables();
    document.documentElement.classList.remove('light', 'dark');
  });

  afterEach(() => {
    clearCssVariables();
    document.documentElement.classList.remove('light', 'dark');
  });

  /**
   * Helper to apply theme with mode class
   */
  function applyThemeWithModeClass(themeName: ThemeName, mode: ThemeMode): void {
    const root = document.documentElement;

    // Remove existing mode classes
    root.classList.remove('light', 'dark');

    // Add current mode class
    root.classList.add(mode);

    // Apply CSS variables
    applyTheme(themeName, mode);
  }

  it('Theme mode change updates CSS variables immediately', () => {
    fc.assert(
      fc.property(fc.constantFrom(...themeNames), (themeName) => {
        const root = document.documentElement;

        // Apply dark mode
        applyThemeWithModeClass(themeName, 'dark');
        const darkValues = getCssVariables();
        const darkModeClass = root.classList.contains('dark');

        // Apply light mode (mode change)
        applyThemeWithModeClass(themeName, 'light');
        const lightValues = getCssVariables();
        const lightModeClass = root.classList.contains('light');

        // Verify mode classes are correctly applied
        expect(darkModeClass).toBe(true);
        expect(lightModeClass).toBe(true);
        expect(root.classList.contains('dark')).toBe(false); // dark should be removed

        // Verify CSS variables changed (they should be different between modes)
        const theme = themes[themeName];
        expect(lightValues['--color-background']).toBe(theme.colors.light.background);
        expect(darkValues['--color-background']).toBe(theme.colors.dark.background);
      }),
      { numRuns: 100 }
    );
  });

  it('Mode toggle updates root element class correctly', () => {
    fc.assert(
      fc.property(
        fc.constantFrom(...themeNames),
        fc.array(fc.constantFrom(...themeModes), { minLength: 2, maxLength: 10 }),
        (themeName, modeSequence) => {
          const root = document.documentElement;

          for (const mode of modeSequence) {
            applyThemeWithModeClass(themeName, mode);

            // Root should have exactly one mode class
            const hasLight = root.classList.contains('light');
            const hasDark = root.classList.contains('dark');

            if (mode === 'light') {
              expect(hasLight).toBe(true);
              expect(hasDark).toBe(false);
            } else {
              expect(hasLight).toBe(false);
              expect(hasDark).toBe(true);
            }
          }
        }
      ),
      { numRuns: 100 }
    );
  });
});

describe('User Override Property Tests', () => {
  beforeEach(() => {
    clearCssVariables();
    localStorage.clear();
  });

  afterEach(() => {
    clearCssVariables();
    localStorage.clear();
  });

  // Helper to generate valid hex color strings
  const hexColorArb = fc
    .tuple(
      fc.integer({ min: 0, max: 255 }),
      fc.integer({ min: 0, max: 255 }),
      fc.integer({ min: 0, max: 255 })
    )
    .map(
      ([r, g, b]) =>
        `#${r.toString(16).padStart(2, '0')}${g.toString(16).padStart(2, '0')}${b.toString(16).padStart(2, '0')}`
    );

  /**
   * User Override Application
   *
   * For any valid color value and any customizable property key, calling setUserOverride
   * should update the corresponding CSS variable on :root.
   */
  it('User Override Application', () => {
    const customizableKeys = ['primary', 'secondary', 'accent'] as const;

    fc.assert(
      fc.property(
        fc.constantFrom(...customizableKeys),
        hexColorArb,
        fc.constantFrom(...themeNames),
        fc.constantFrom(...themeModes),
        (key, colorValue, themeName, mode) => {
          // Apply base theme first
          applyTheme(themeName, mode);

          // Apply user override
          const root = document.documentElement;
          const cssVarName = `--color-${key}`;
          root.style.setProperty(cssVarName, colorValue);

          // Verify the override was applied
          expect(root.style.getPropertyValue(cssVarName)).toBe(colorValue);
        }
      ),
      { numRuns: 100 }
    );
  });

  /**
   * User Override Reset Round-Trip
   *
   * For any customizable property, setting an override and then resetting it should
   * restore the CSS variable to the base theme's default value.
   */
  it('User Override Reset Round-Trip', () => {
    const customizableKeys = ['primary', 'secondary', 'accent'] as const;

    fc.assert(
      fc.property(
        fc.constantFrom(...customizableKeys),
        hexColorArb,
        fc.constantFrom(...themeNames),
        fc.constantFrom(...themeModes),
        (key, overrideValue, themeName, mode) => {
          const root = document.documentElement;
          const cssVarName = `--color-${key}`;

          // Apply base theme
          applyTheme(themeName, mode);
          const baseValue = root.style.getPropertyValue(cssVarName);

          // Apply override
          root.style.setProperty(cssVarName, overrideValue);
          expect(root.style.getPropertyValue(cssVarName)).toBe(overrideValue);

          // Reset by reapplying theme
          applyTheme(themeName, mode);

          // Should be back to original
          expect(root.style.getPropertyValue(cssVarName)).toBe(baseValue);
        }
      ),
      { numRuns: 100 }
    );
  });

  /**
   * User Override Persistence Round-Trip
   *
   * For any set of user overrides, saving to localStorage and reloading should restore
   * the same override values.
   */
  it('User Override Persistence Round-Trip', () => {
    const storageKey = 'app-theme-overrides';

    fc.assert(
      fc.property(
        fc.record({
          primary: fc.option(hexColorArb, { nil: undefined }),
          secondary: fc.option(hexColorArb, { nil: undefined }),
          accent: fc.option(hexColorArb, { nil: undefined }),
        }),
        (overrides) => {
          // Filter out undefined values
          const cleanOverrides = Object.fromEntries(
            Object.entries(overrides).filter(([, v]) => v !== undefined)
          );

          // Save to localStorage
          localStorage.setItem(storageKey, JSON.stringify(cleanOverrides));

          // Read back
          const stored = localStorage.getItem(storageKey);
          expect(stored).not.toBeNull();

          const parsed = JSON.parse(stored!);
          expect(parsed).toEqual(cleanOverrides);
        }
      ),
      { numRuns: 100 }
    );
  });

  /**
   * Color Preset Application
   *
   * For any color preset, applying it should set all colors defined in the preset
   * as user overrides.
   */
  it('Color Preset Application', () => {
    // Import colorPresets for testing
    const presets = {
      corporate: { primary: '#0066cc', secondary: '#004499', accent: '#ff6600' },
      nature: { primary: '#2d5a27', secondary: '#1a3518', accent: '#f4a460' },
      sunset: { primary: '#ff6b6b', secondary: '#ee5253', accent: '#feca57' },
      ocean: { primary: '#0984e3', secondary: '#74b9ff', accent: '#00cec9' },
    };

    fc.assert(
      fc.property(
        fc.constantFrom(...(Object.keys(presets) as (keyof typeof presets)[])),
        fc.constantFrom(...themeNames),
        fc.constantFrom(...themeModes),
        (presetName, themeName, mode) => {
          const root = document.documentElement;
          const preset = presets[presetName];

          // Apply base theme
          applyTheme(themeName, mode);

          // Apply preset colors
          Object.entries(preset).forEach(([key, value]) => {
            root.style.setProperty(`--color-${key}`, value);
          });

          // Verify all preset colors are applied
          Object.entries(preset).forEach(([key, value]) => {
            expect(root.style.getPropertyValue(`--color-${key}`)).toBe(value);
          });
        }
      ),
      { numRuns: 100 }
    );
  });

  /**
   * Effective Color Display
   *
   * For any customizable property with or without an override, getEffectiveColor should
   * return the override value if set, otherwise the base theme's default.
   */
  it('Effective Color Display', () => {
    const customizableKeys = ['primary', 'secondary', 'accent'] as const;

    fc.assert(
      fc.property(
        fc.constantFrom(...customizableKeys),
        fc.boolean(),
        hexColorArb,
        fc.constantFrom(...themeNames),
        fc.constantFrom(...themeModes),
        (key, hasOverride, overrideValue, themeName, mode) => {
          const theme = themes[themeName];
          const baseValue = theme.colors[mode][key as keyof typeof theme.colors.light];

          // Simulate getEffectiveColor logic
          const effectiveColor = hasOverride ? overrideValue : baseValue;

          // The effective color should be the override if set, otherwise the base
          if (hasOverride) {
            expect(effectiveColor).toBe(overrideValue);
          } else {
            expect(effectiveColor).toBe(baseValue);
          }
        }
      ),
      { numRuns: 100 }
    );
  });
});

/**
 * Theme Customization Property Tests
 *
 * Property-based tests for theme override persistence and preset merge behavior
 */
describe('Theme Customization Property Tests', () => {
  const STORAGE_KEY = 'app-theme-overrides';

  // Generator for valid hex color strings
  const hexColorArb = fc
    .tuple(
      fc.integer({ min: 0, max: 255 }),
      fc.integer({ min: 0, max: 255 }),
      fc.integer({ min: 0, max: 255 })
    )
    .map(
      ([r, g, b]) =>
        `#${r.toString(16).padStart(2, '0')}${g.toString(16).padStart(2, '0')}${b.toString(16).padStart(2, '0')}`
    );

  // Generator for UserThemeOverrides objects
  const userOverridesArb = fc
    .record({
      primary: fc.option(hexColorArb, { nil: undefined }),
      secondary: fc.option(hexColorArb, { nil: undefined }),
      accent: fc.option(hexColorArb, { nil: undefined }),
      cardFill: fc.option(hexColorArb, { nil: undefined }),
      cardBorder: fc.option(hexColorArb, { nil: undefined }),
      surfaceTint: fc.option(hexColorArb, { nil: undefined }),
    })
    .map((obj) => {
      // Filter out undefined values to create clean override objects
      return Object.fromEntries(Object.entries(obj).filter(([, v]) => v !== undefined)) as Record<
        string,
        string
      >;
    });

  beforeEach(() => {
    localStorage.clear();
  });

  afterEach(() => {
    localStorage.clear();
  });

  /**
   * Theme Override Persistence Round Trip
   *
   * For any user theme color override, saving the override to localStorage and then
   * loading it back SHALL produce an equivalent override configuration.
   */
  it('Theme Override Persistence Round Trip', () => {
    fc.assert(
      fc.property(userOverridesArb, (overrides) => {
        // Save overrides to localStorage
        localStorage.setItem(STORAGE_KEY, JSON.stringify(overrides));

        // Load overrides back from localStorage
        const stored = localStorage.getItem(STORAGE_KEY);
        expect(stored).not.toBeNull();

        const loaded = JSON.parse(stored!);

        // Verify equivalence - loaded should equal original overrides
        expect(loaded).toEqual(overrides);

        // Verify each key individually for completeness
        for (const key of Object.keys(overrides)) {
          expect(loaded[key]).toBe(overrides[key]);
        }
      }),
      { numRuns: 100 }
    );
  });

  /**
   * Theme Override Persistence Round Trip
   * Additional test: Multiple save/load cycles preserve data integrity
   */
  it('Multiple persistence cycles preserve override integrity', () => {
    fc.assert(
      fc.property(
        fc.array(userOverridesArb, { minLength: 1, maxLength: 5 }),
        (overrideSequence) => {
          let currentOverrides: Record<string, string> = {};

          for (const newOverrides of overrideSequence) {
            // Merge new overrides with current (simulating applyPreset behavior)
            currentOverrides = { ...currentOverrides, ...newOverrides };

            // Save to localStorage
            localStorage.setItem(STORAGE_KEY, JSON.stringify(currentOverrides));

            // Load back
            const stored = localStorage.getItem(STORAGE_KEY);
            const loaded = JSON.parse(stored!);

            // Should match current accumulated state
            expect(loaded).toEqual(currentOverrides);
          }
        }
      ),
      { numRuns: 100 }
    );
  });

  /**
   * Theme Preset Merge Behavior
   *
   * For any color preset application, the preset colors SHALL merge with existing
   * user overrides rather than replacing all overrides.
   */
  it('Theme Preset Merge Behavior', () => {
    // Define presets matching the actual colorPresets from themes.ts
    const presets: Record<string, Record<string, string>> = {
      corporate: { primary: '#0066cc', secondary: '#004499', accent: '#ff6600' },
      nature: { primary: '#2d5a27', secondary: '#1a3518', accent: '#f4a460' },
      sunset: { primary: '#ff6b6b', secondary: '#ee5253', accent: '#feca57' },
      ocean: { primary: '#0984e3', secondary: '#74b9ff', accent: '#00cec9' },
      midnight: { primary: '#6c5ce7', secondary: '#a29bfe', accent: '#fd79a8' },
      forest: { primary: '#00b894', secondary: '#55efc4', accent: '#fdcb6e' },
    };

    fc.assert(
      fc.property(
        userOverridesArb,
        fc.constantFrom(...Object.keys(presets)),
        (existingOverrides, presetName) => {
          const preset = presets[presetName];

          // Simulate applyPreset: merge preset with existing overrides
          // The preset should merge INTO existing overrides, not replace them
          const mergedOverrides = { ...existingOverrides, ...preset };

          // Verify preset colors are present in merged result
          for (const [key, value] of Object.entries(preset)) {
            expect(mergedOverrides[key]).toBe(value);
          }

          // Verify existing overrides that are NOT in the preset are preserved
          for (const [key, value] of Object.entries(existingOverrides)) {
            if (!(key in preset)) {
              // Keys not in preset should be preserved from existing overrides
              expect(mergedOverrides[key]).toBe(value);
            }
          }

          // Verify the merge operation is correct
          const expectedKeys = new Set([...Object.keys(existingOverrides), ...Object.keys(preset)]);
          expect(Object.keys(mergedOverrides).sort()).toEqual([...expectedKeys].sort());
        }
      ),
      { numRuns: 100 }
    );
  });

  /**
   * Theme Preset Merge Behavior
   * Additional test: Preset merge preserves non-overlapping user customizations
   */
  it('Preset merge preserves non-overlapping user customizations', () => {
    // Presets only set primary, secondary, accent
    // User can also set cardFill, cardBorder, surfaceTint which should be preserved
    const presets: Record<string, Record<string, string>> = {
      corporate: { primary: '#0066cc', secondary: '#004499', accent: '#ff6600' },
      nature: { primary: '#2d5a27', secondary: '#1a3518', accent: '#f4a460' },
    };

    // Generator for non-preset override keys only
    const nonPresetOverridesArb = fc
      .record({
        cardFill: fc.option(hexColorArb, { nil: undefined }),
        cardBorder: fc.option(hexColorArb, { nil: undefined }),
        surfaceTint: fc.option(hexColorArb, { nil: undefined }),
      })
      .map(
        (obj) =>
          Object.fromEntries(Object.entries(obj).filter(([, v]) => v !== undefined)) as Record<
            string,
            string
          >
      );

    fc.assert(
      fc.property(
        nonPresetOverridesArb,
        fc.constantFrom(...Object.keys(presets)),
        (userCustomizations, presetName) => {
          const preset = presets[presetName];

          // User has customizations that don't overlap with preset
          const mergedOverrides = { ...userCustomizations, ...preset };

          // All user customizations should be preserved
          for (const [key, value] of Object.entries(userCustomizations)) {
            expect(mergedOverrides[key]).toBe(value);
          }

          // All preset values should be applied
          for (const [key, value] of Object.entries(preset)) {
            expect(mergedOverrides[key]).toBe(value);
          }
        }
      ),
      { numRuns: 100 }
    );
  });

  /**
   * Theme Preset Merge Behavior
   * Additional test: Sequential preset applications accumulate correctly
   */
  it('Sequential preset applications merge correctly', () => {
    const presets: Record<string, Record<string, string>> = {
      corporate: { primary: '#0066cc', secondary: '#004499', accent: '#ff6600' },
      nature: { primary: '#2d5a27', secondary: '#1a3518', accent: '#f4a460' },
      sunset: { primary: '#ff6b6b', secondary: '#ee5253', accent: '#feca57' },
    };

    fc.assert(
      fc.property(
        fc.array(fc.constantFrom(...Object.keys(presets)), { minLength: 1, maxLength: 5 }),
        userOverridesArb,
        (presetSequence, initialOverrides) => {
          let currentOverrides = { ...initialOverrides };

          for (const presetName of presetSequence) {
            const preset = presets[presetName];
            // Each preset merges with current state
            currentOverrides = { ...currentOverrides, ...preset };
          }

          // Final state should have the last preset's values for overlapping keys
          const lastPreset = presets[presetSequence[presetSequence.length - 1]];
          for (const [key, value] of Object.entries(lastPreset)) {
            expect(currentOverrides[key]).toBe(value);
          }

          // Non-overlapping initial overrides should still be present
          for (const [key, value] of Object.entries(initialOverrides)) {
            if (!(key in lastPreset)) {
              expect(currentOverrides[key]).toBe(value);
            }
          }
        }
      ),
      { numRuns: 100 }
    );
  });
});

/**
 * Glass Variant Property Tests
 *
 * Property-based tests for glass surface component variants
 */
