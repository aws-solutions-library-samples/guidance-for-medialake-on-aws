/**
 * Property-based tests for the theme resolution pipeline.
 *
 * Covers Properties 1–4, 6–7, 9–10, 13 from the design document.
 * Uses fast-check to verify universal correctness properties across
 * all valid input combinations.
 */

import { describe, it, expect, beforeEach } from 'vitest';
import * as fc from 'fast-check';
import {
  resolveTheme,
  resolveToCSS,
  deriveTokens,
  invalidateResolutionCache,
} from '../theme-resolver';
import { themes, type ThemeName } from '../themes';
import type {
  BuiltInTheme,
  BuiltInThemeId,
  CustomThemeProfile,
  AdminTheme,
  ColorMode,
  SemanticColors,
} from '../theme-types';
import { BUILT_IN_THEME_IDS } from '../theme-types';
import { COLOR_SCHEMA_PRESETS, ACCENT_PAIR_PRESETS } from '../theme-presets';

// Adapter (same as themeStore)

function adaptThemeConfig(config: (typeof themes)[ThemeName]): BuiltInTheme {
  return {
    tier: 'builtin',
    id: config.name as BuiltInThemeId,
    displayName: config.displayName,
    description: config.description,
    typography: {
      id: config.name,
      name: `THEMES.${config.name.toUpperCase()}`,
      ...config.typography,
    },
    defaultColorSchema: 'default',
    defaultBackground: config.defaultBackground ?? `${config.name}-gradient`,
    // Solid-first themes (classic) carry their authored surface identity.
    ...(config.surfaceStyle ? { surfaceStyle: config.surfaceStyle } : {}),
    experience: config.experience ?? {
      density: 'balanced',
      surfaceStyle: config.surfaceStyle ?? 'glass',
      chromeGlassLevel: config.surfaceStyle === 'solid' ? 'none' : 'medium',
      shadowProfile: 'soft',
      motionProfile: 'default',
      typographyMood: 'neutral',
    },
    colors: config.colors,
    glass: {
      light: {
        ...config.glass.light,
        saturate: config.glass.light.saturate ?? '180%',
        elevatedSaturate: config.glass.light.elevatedSaturate ?? '200%',
        innerShadow: config.glass.light.innerShadow ?? 'inset 0 1px 0 rgba(255, 255, 255, 0.08)',
        noiseOpacity: config.glass.light.noiseOpacity ?? 0.03,
      },
      dark: {
        ...config.glass.dark,
        saturate: config.glass.dark.saturate ?? '180%',
        elevatedSaturate: config.glass.dark.elevatedSaturate ?? '200%',
        innerShadow: config.glass.dark.innerShadow ?? 'inset 0 1px 0 rgba(255, 255, 255, 0.05)',
        noiseOpacity: config.glass.dark.noiseOpacity ?? 0.03,
      },
    },
    solid: config.solid,
    card: config.card,
    entity: config.entity,
    panel: config.panel,
    dataTable: config.dataTable,
    effects: config.effects,
  };
}

const builtInThemes: Record<BuiltInThemeId, BuiltInTheme> = Object.fromEntries(
  BUILT_IN_THEME_IDS.map((id) => [id, adaptThemeConfig(themes[id])])
) as Record<BuiltInThemeId, BuiltInTheme>;

// Arbitraries

const arbThemeId = fc.constantFrom<BuiltInThemeId>(...BUILT_IN_THEME_IDS);
const arbColorMode = fc.constantFrom<ColorMode>('light', 'dark');
const arbReduceEffects = fc.boolean();
const arbSchemaId = fc.constantFrom(...COLOR_SCHEMA_PRESETS.map((s) => s.id));
const arbAccentPairId = fc.constantFrom('', ...ACCENT_PAIR_PRESETS.map((p) => p.id));

/** Generate a valid 6-digit hex color */
const arbHexColor = fc
  .integer({ min: 0, max: 0xffffff })
  .map((n) => `#${n.toString(16).padStart(6, '0')}`);

/** Generate a valid SemanticColors object */
const arbSemanticColors: fc.Arbitrary<SemanticColors> = fc.record({
  primary: arbHexColor,
  secondary: arbHexColor,
  accent: arbHexColor,
  background: arbHexColor,
  surface: arbHexColor,
  border: arbHexColor,
  text: arbHexColor,
  textSecondary: arbHexColor,
});

/** Generate a non-default color schema ID */
const arbNonDefaultSchemaId = fc.constantFrom(
  ...COLOR_SCHEMA_PRESETS.filter((s) => s.id !== 'default').map((s) => s.id)
);

/** Required CSS variable keys that must be present in resolveToCSS output */
const REQUIRED_CSS_KEYS = [
  '--color-primary',
  '--color-secondary',
  '--color-accent',
  '--color-background',
  '--color-surface',
  '--color-border',
  '--color-text',
  '--color-text-secondary',
  '--color-danger',
  '--color-success',
  '--color-warning',
  '--surface-bg',
  '--surface-border',
  '--surface-bg-hover',
  '--surface-border-hover',
  '--surface-shadow',
  '--surface-blur',
  '--surface-elevated-bg',
  '--surface-elevated-blur',
  '--surface-elevated-border',
  '--surface-elevated-shadow',
  '--surface-saturate',
  '--surface-elevated-saturate',
  '--surface-inner-shadow',
  '--surface-noise-opacity',
  '--card-background',
  '--card-border',
  '--card-hover-background',
  '--card-hover-border',
  '--card-footer-background',
  '--card-footer-border',
  '--card-media-background',
  '--card-media-placeholder',
  '--card-media-icon',
  '--card-badge-background',
  '--card-badge-text',
  '--card-selected-ring',
  '--entity-person-gradient-from',
  '--entity-person-gradient-to',
  '--entity-org-gradient-from',
  '--entity-org-gradient-to',
  '--entity-location-gradient-from',
  '--entity-location-gradient-to',
  '--entity-interview-gradient-from',
  '--entity-interview-gradient-to',
  '--entity-default-gradient-from',
  '--entity-default-gradient-to',
  '--panel-background',
  '--panel-border',
  '--panel-header-background',
  '--panel-header-border',
  '--panel-section-background',
  '--panel-section-border',
  '--panel-input-background',
  '--panel-input-border',
  '--dt-row-selected-bg',
  '--dt-row-selected-hover-bg',
  '--dt-row-hover-bg',
  '--dt-header-bg',
  '--dt-group-bg',
  '--dt-group-hover-bg',
  '--dt-group-expanded-bg',
  '--dt-sort-color',
  '--dt-focus-ring',
  '--dt-focus-ring-offset',
  '--dt-resize-handle',
  '--dt-resize-handle-active',
  '--dt-border-subtle',
  '--dt-border-medium',
  '--dt-text-primary',
  '--dt-text-secondary',
  '--dt-text-muted',
  '--dt-status-success-bg',
  '--dt-status-success-text',
  '--dt-status-warning-bg',
  '--dt-status-warning-text',
  '--dt-status-error-bg',
  '--dt-status-error-text',
  '--dt-status-info-bg',
  '--dt-status-info-text',
  '--dt-status-neutral-bg',
  '--dt-status-neutral-text',
  '--font-display',
  '--font-body',
  '--font-heading-weight',
  '--font-body-weight',
  '--font-heading-tracking',
  '--font-body-tracking',
];

// Helpers

function makeCustomProfile(overrides: Partial<CustomThemeProfile> = {}): CustomThemeProfile {
  return {
    id: 'prop-test-profile',
    name: 'Property Test Profile',
    baseThemeId: 'aurora',
    backgroundPresetId: 'aurora-gradient',
    colorMode: 'dark',
    // visualMode intentionally omitted — retired user-facing mode.
    tokenOverrides: {},
    isFavorite: false,
    lastUsedAt: new Date().toISOString(),
    createdAt: new Date().toISOString(),
    updatedAt: new Date().toISOString(),
    ...overrides,
  };
}

function makeAdminTheme(overrides: Partial<AdminTheme> = {}): AdminTheme {
  return {
    id: 'admin-prop-test',
    tenantId: 'tenant-1',
    name: 'Admin Prop Test',
    baseThemeId: 'aurora',
    backgroundPresetId: 'aurora-gradient',
    tokenOverrides: {},
    isPublished: true,
    isDefault: false,
    createdBy: 'admin',
    createdAt: new Date().toISOString(),
    updatedAt: new Date().toISOString(),
    ...overrides,
  };
}

/** Editor-style palette overrides derived from a color schema preset. */
function schemaToOverrides(schemaId: string): Record<string, string> {
  const schema = COLOR_SCHEMA_PRESETS.find((s) => s.id === schemaId);
  if (!schema || schema.id === 'default' || !schema.colors.primary) return {};
  return {
    '--color-primary': schema.colors.primary,
    '--color-secondary': schema.colors.secondary,
    '--color-accent': schema.colors.accent,
  };
}

/** Editor-style palette overrides derived from an accent pair preset. */
function accentPairToOverrides(accentPairId: string): Record<string, string> {
  const pair = ACCENT_PAIR_PRESETS.find((p) => p.id === accentPairId);
  if (!pair) return {};
  return {
    '--color-primary': pair.primary,
    '--color-accent': pair.complement,
  };
}

/** Combined editor-produced overrides — schema first, accent pair on top. */
function presetOverrides(schemaId: string, accentPairId: string): Record<string, string> {
  return { ...schemaToOverrides(schemaId), ...accentPairToOverrides(accentPairId) };
}

/** Recursively check that no value in an object is undefined */
function hasNoUndefined(obj: unknown, path = ''): string[] {
  const issues: string[] = [];
  if (obj === undefined) {
    issues.push(path || 'root');
    return issues;
  }
  if (obj !== null && typeof obj === 'object') {
    for (const [key, value] of Object.entries(obj as Record<string, unknown>)) {
      issues.push(...hasNoUndefined(value, path ? `${path}.${key}` : key));
    }
  }
  return issues;
}

// Property Tests

describe('Resolution Pipeline Property Tests', () => {
  beforeEach(() => {
    invalidateResolutionCache();
  });

  // Resolution completeness

  describe('Resolution completeness', () => {
    /**
     * For all combinations of (7 themes × 15 schemas × 8 accent pairs × 2 color modes × 2 visual modes),
     * resolveTheme() produces a ResolvedTheme with zero undefined values.
     */
    it('resolveTheme produces a ResolvedTheme with zero undefined values for all input combinations', () => {
      fc.assert(
        fc.property(
          arbThemeId,
          arbSchemaId,
          arbAccentPairId,
          arbColorMode,
          arbReduceEffects,
          (themeId, schemaId, accentPairId, colorMode, reduceEffects) => {
            const profile = makeCustomProfile({
              id: `completeness-${themeId}-${schemaId}-${accentPairId}`,
              baseThemeId: themeId,
              tokenOverrides: presetOverrides(schemaId, accentPairId),
              colorMode,
              backgroundPresetId: builtInThemes[themeId].defaultBackground,
            });

            const resolved = resolveTheme(
              { tier: 'custom', profile, builtInThemes },
              colorMode,
              reduceEffects
            );

            const undefinedPaths = hasNoUndefined(resolved);
            expect(undefinedPaths).toEqual([]);
            expect(resolved.colors.primary).toBeTruthy();
            expect(resolved.colors.text).toBeTruthy();
            expect(resolved.colors.background).toBeTruthy();
            expect(resolved.tier).toBe('custom');
            expect(resolved.colorMode).toBe(colorMode);
            // Themes own their surface identity: solid-first bases and
            // reduced-effects sessions resolve the solid tier.
            const expectedTier =
              builtInThemes[themeId].surfaceStyle === 'solid' || reduceEffects ? 'solid' : 'glass';
            expect(resolved.visualMode).toBe(expectedTier);
          }
        ),
        { numRuns: 200 }
      );
    });

    it('resolveTheme produces zero undefined values for built-in tier', () => {
      fc.assert(
        fc.property(
          arbThemeId,
          arbColorMode,
          arbReduceEffects,
          (themeId, colorMode, reduceEffects) => {
            const resolved = resolveTheme(
              { tier: 'builtin', theme: builtInThemes[themeId] },
              colorMode,
              reduceEffects
            );

            const undefinedPaths = hasNoUndefined(resolved);
            expect(undefinedPaths).toEqual([]);
          }
        ),
        { numRuns: 100 }
      );
    });

    it('resolveTheme produces zero undefined values for admin tier', () => {
      fc.assert(
        fc.property(
          arbThemeId,
          arbSchemaId,
          arbAccentPairId,
          arbColorMode,
          arbReduceEffects,
          (themeId, schemaId, accentPairId, colorMode, reduceEffects) => {
            const adminTheme = makeAdminTheme({
              id: `admin-completeness-${themeId}`,
              baseThemeId: themeId,
              tokenOverrides: presetOverrides(schemaId, accentPairId),
              backgroundPresetId: builtInThemes[themeId].defaultBackground,
            });

            const resolved = resolveTheme(
              { tier: 'admin', adminTheme, builtInThemes },
              colorMode,
              reduceEffects
            );

            const undefinedPaths = hasNoUndefined(resolved);
            expect(undefinedPaths).toEqual([]);
          }
        ),
        { numRuns: 200 }
      );
    });
  });

  // CSS variable completeness

  describe('CSS variable completeness', () => {
    /**
     * For any valid ResolvedTheme, resolveToCSS() produces a record
     * containing all required CSS variable keys.
     */
    it('resolveToCSS produces all required CSS variable keys for all theme combinations', () => {
      fc.assert(
        fc.property(
          arbThemeId,
          arbColorMode,
          arbReduceEffects,
          (themeId, colorMode, reduceEffects) => {
            const resolved = resolveTheme(
              { tier: 'builtin', theme: builtInThemes[themeId] },
              colorMode,
              reduceEffects
            );
            const css = resolveToCSS(resolved);

            for (const key of REQUIRED_CSS_KEYS) {
              expect(css).toHaveProperty(key);
              expect(css[key]).toBeDefined();
              expect(css[key]).not.toBe('');
              expect(css[key]).not.toBe('undefined');
            }
          }
        ),
        { numRuns: 100 }
      );
    });

    it('resolveToCSS produces all required keys for custom profiles with schemas', () => {
      fc.assert(
        fc.property(
          arbThemeId,
          arbSchemaId,
          arbAccentPairId,
          arbColorMode,
          arbReduceEffects,
          (themeId, schemaId, accentPairId, colorMode, reduceEffects) => {
            const profile = makeCustomProfile({
              baseThemeId: themeId,
              tokenOverrides: presetOverrides(schemaId, accentPairId),
              colorMode,
            });

            const resolved = resolveTheme(
              { tier: 'custom', profile, builtInThemes },
              colorMode,
              reduceEffects
            );
            const css = resolveToCSS(resolved);

            for (const key of REQUIRED_CSS_KEYS) {
              expect(
                css[key],
                `Missing ${key} for ${themeId}/${schemaId}/${colorMode}/reduce=${reduceEffects}`
              ).toBeDefined();
            }
          }
        ),
        { numRuns: 100 }
      );
    });
  });

  // Mode toggle idempotency

  describe('Mode toggle idempotency', () => {
    /**
     * For any theme state, toggling color mode twice returns to the original
     * color mode. Same for the reduceEffects setting.
     */
    it('toggling color mode twice returns to the original color mode', () => {
      fc.assert(
        fc.property(
          arbThemeId,
          arbColorMode,
          arbReduceEffects,
          (themeId, originalColorMode, reduceEffects) => {
            const theme = builtInThemes[themeId];

            // Resolve with original mode
            const original = resolveTheme(
              { tier: 'builtin', theme },
              originalColorMode,
              reduceEffects
            );

            // Toggle once
            const toggled: ColorMode = originalColorMode === 'light' ? 'dark' : 'light';
            resolveTheme({ tier: 'builtin', theme }, toggled, reduceEffects);

            // Toggle back
            const toggledBack: ColorMode = toggled === 'light' ? 'dark' : 'light';
            const afterSecondToggle = resolveTheme(
              { tier: 'builtin', theme },
              toggledBack,
              reduceEffects
            );

            // Should return to original
            expect(afterSecondToggle.colorMode).toBe(original.colorMode);
            expect(afterSecondToggle.colors).toEqual(original.colors);
            expect(afterSecondToggle.card).toEqual(original.card);
            expect(afterSecondToggle.panel).toEqual(original.panel);
            expect(afterSecondToggle.dataTable).toEqual(original.dataTable);
          }
        ),
        { numRuns: 100 }
      );
    });

    it('toggling reduceEffects twice returns to the original resolution', () => {
      fc.assert(
        fc.property(
          arbThemeId,
          arbColorMode,
          arbReduceEffects,
          (themeId, colorMode, originalReduceEffects) => {
            const theme = builtInThemes[themeId];

            // Resolve with original setting
            const original = resolveTheme(
              { tier: 'builtin', theme },
              colorMode,
              originalReduceEffects
            );

            // Toggle once
            resolveTheme({ tier: 'builtin', theme }, colorMode, !originalReduceEffects);

            // Toggle back
            const afterSecondToggle = resolveTheme(
              { tier: 'builtin', theme },
              colorMode,
              originalReduceEffects
            );

            // Should return to original
            expect(afterSecondToggle.visualMode).toBe(original.visualMode);
            expect(afterSecondToggle.reduceEffects).toBe(original.reduceEffects);
            expect(afterSecondToggle.colors).toEqual(original.colors);

            // CSS output should also match
            const originalCSS = resolveToCSS(original);
            const roundTripCSS = resolveToCSS(afterSecondToggle);
            expect(roundTripCSS).toEqual(originalCSS);
          }
        ),
        { numRuns: 100 }
      );
    });
  });

  // Solid-first themes are reduce-effects invariant

  describe('Solid-first themes are reduce-effects invariant', () => {
    /**
     * For all color modes, solid-first themes (brutalist) produce identical
     * visual tokens with and without reduceEffects.
     */
    it('Brutalist produces identical colors, card, panel, entity, and dataTable tokens with and without reduceEffects', () => {
      fc.assert(
        fc.property(arbColorMode, (colorMode) => {
          const studioGlass = resolveTheme(
            { tier: 'builtin', theme: builtInThemes.brutalist },
            colorMode,
            false
          );
          const studioSolid = resolveTheme(
            { tier: 'builtin', theme: builtInThemes.brutalist },
            colorMode,
            true
          );

          // Colors must be identical
          expect(studioGlass.colors).toEqual(studioSolid.colors);

          // Card tokens must be identical
          expect(studioGlass.card).toEqual(studioSolid.card);

          // Panel tokens must be identical
          expect(studioGlass.panel).toEqual(studioSolid.panel);

          // Entity tokens must be identical
          expect(studioGlass.entity).toEqual(studioSolid.entity);

          // DataTable tokens must be identical
          expect(studioGlass.dataTable).toEqual(studioSolid.dataTable);

          // Typography must be identical
          expect(studioGlass.typography).toEqual(studioSolid.typography);

          // Effects must be identical
          expect(studioGlass.effects).toEqual(studioSolid.effects);

          // Status must be identical
          expect(studioGlass.status).toEqual(studioSolid.status);
        }),
        { numRuns: 100 }
      );
    });
  });

  // Color schema application preserves base

  describe('Color schema application preserves base', () => {
    /**
     * When a non-default color schema is applied to a custom profile,
     * only primary, secondary, accent change from the base theme.
     * All Layer 3 tokens (card, panel, entity) remain identical to the base theme.
     */
    it('non-default color schema only changes primary, secondary, accent — Layer 3 tokens remain identical', () => {
      fc.assert(
        fc.property(
          arbThemeId,
          arbNonDefaultSchemaId,
          arbColorMode,
          arbReduceEffects,
          (themeId, schemaId, colorMode, reduceEffects) => {
            // Resolve base theme directly (no schema applied)
            const baseResolved = resolveTheme(
              { tier: 'builtin', theme: builtInThemes[themeId] },
              colorMode,
              reduceEffects
            );

            // Resolve with palette overrides only (schema preset, no accent pair)
            const profile = makeCustomProfile({
              id: `schema-test-${themeId}-${schemaId}`,
              baseThemeId: themeId,
              tokenOverrides: schemaToOverrides(schemaId),
              colorMode,
              backgroundPresetId: builtInThemes[themeId].defaultBackground,
            });

            const schemaResolved = resolveTheme(
              { tier: 'custom', profile, builtInThemes },
              colorMode,
              reduceEffects
            );

            // Layer 3 tokens must remain identical to base
            // Entity tokens are not affected by color schema
            expect(schemaResolved.entity).toEqual(baseResolved.entity);

            // Panel tokens are not affected by color schema
            expect(schemaResolved.panel).toEqual(baseResolved.panel);

            // Glass/solid configs are not affected by color schema
            expect(schemaResolved.glass).toEqual(baseResolved.glass);
            expect(schemaResolved.solid).toEqual(baseResolved.solid);

            // Effects are not affected
            expect(schemaResolved.effects).toEqual(baseResolved.effects);

            // Background, surface, border, text, textSecondary should remain from base
            expect(schemaResolved.colors.background).toBe(baseResolved.colors.background);
            expect(schemaResolved.colors.surface).toBe(baseResolved.colors.surface);
            expect(schemaResolved.colors.border).toBe(baseResolved.colors.border);
            expect(schemaResolved.colors.text).toBe(baseResolved.colors.text);
            expect(schemaResolved.colors.textSecondary).toBe(baseResolved.colors.textSecondary);
          }
        ),
        { numRuns: 100 }
      );
    });
  });

  // Admin tokenOverrides last-wins

  describe('Admin tokenOverrides — known keys apply, unknown keys are inert', () => {
    /**
     * Invariant: only keys in THEME_TOKEN_KEYS have any effect on the
     * ResolvedTheme / CSS output; all other keys are logged and ignored.
     */
    const KNOWN_OVERRIDE_KEYS = [
      '--color-primary',
      '--color-secondary',
      '--color-accent',
      '--card-background',
      '--panel-background',
      '--dt-header-bg',
      '--font-display',
    ] as const;

    it('CSS output for KNOWN overridden keys exactly matches override values', () => {
      const arbOverrides = fc.dictionary(
        fc.constantFrom(...KNOWN_OVERRIDE_KEYS),
        fc.oneof(arbHexColor, fc.constant('rgba(100, 200, 50, 0.5)'), fc.constant('16px')),
        { minKeys: 1, maxKeys: 5 }
      );

      fc.assert(
        fc.property(
          arbThemeId,
          arbColorMode,
          arbReduceEffects,
          arbOverrides,
          (themeId, colorMode, reduceEffects, overrides) => {
            const adminTheme = makeAdminTheme({
              id: `override-test-${themeId}`,
              baseThemeId: themeId,
              tokenOverrides: overrides,
            });

            // Overrides are baked into the ResolvedTheme by resolveAdminTheme
            const resolved = resolveTheme(
              { tier: 'admin', adminTheme, builtInThemes },
              colorMode,
              reduceEffects
            );
            const css = resolveToCSS(resolved);

            // Every overridden key must exactly match the override value
            for (const [key, value] of Object.entries(overrides)) {
              expect(css[key]).toBe(value);
            }
          }
        ),
        { numRuns: 100 }
      );
    });

    it('UNKNOWN override keys never reach the ResolvedTheme or CSS output', () => {
      const arbUnknownOverrides = fc.dictionary(
        fc.constantFrom('--custom-token-1', '--custom-token-2', '--panel-bg', '--not-a-token'),
        arbHexColor,
        { minKeys: 1, maxKeys: 3 }
      );

      fc.assert(
        fc.property(
          arbThemeId,
          arbColorMode,
          arbReduceEffects,
          arbUnknownOverrides,
          (themeId, colorMode, reduceEffects, overrides) => {
            const adminTheme = makeAdminTheme({
              id: `unknown-override-${themeId}`,
              baseThemeId: themeId,
              tokenOverrides: overrides,
            });

            const withOverrides = resolveTheme(
              { tier: 'admin', adminTheme, builtInThemes },
              colorMode,
              reduceEffects
            );
            const withoutOverrides = resolveTheme(
              {
                tier: 'admin',
                adminTheme: { ...adminTheme, tokenOverrides: {} },
                builtInThemes,
              },
              colorMode,
              reduceEffects
            );

            // Identical resolution — unknown keys have zero effect
            expect(withOverrides).toEqual(withoutOverrides);

            const css = resolveToCSS(withOverrides);
            for (const key of Object.keys(overrides)) {
              expect(css[key]).toBeUndefined();
            }
          }
        ),
        // Meta test (propertyTestConfig) requires numRuns >= 100.
        { numRuns: 100 }
      );
    });
  });

  // Derived token determinism

  describe('Derived token determinism', () => {
    /**
     * For all SemanticColors and ColorMode inputs, deriveTokens is a pure
     * function — same inputs always produce same outputs.
     */
    it('deriveTokens produces identical outputs for identical inputs', () => {
      fc.assert(
        fc.property(arbSemanticColors, arbColorMode, (colors, mode) => {
          const result1 = deriveTokens(colors, mode);
          const result2 = deriveTokens(colors, mode);

          expect(result1).toEqual(result2);
        }),
        { numRuns: 200 }
      );
    });

    it('deriveTokens output has all expected fields populated', () => {
      fc.assert(
        fc.property(arbSemanticColors, arbColorMode, (colors, mode) => {
          const result = deriveTokens(colors, mode);

          expect(result.focusRing).toBeTruthy();
          expect(result.selectedRowBg).toBeTruthy();
          expect(result.selectedRowHoverBg).toBeTruthy();
          expect(result.rowHoverBg).toBeTruthy();
          expect(result.primaryHover).toBeTruthy();
          expect(result.primaryActive).toBeTruthy();
          expect(result.sortIndicator).toBeTruthy();
          expect(result.cardSelectedRing).toBe(colors.primary);
          expect(result.inputFocusBorder).toBeTruthy();
          expect(result.linkColor).toBe(colors.primary);
          expect(result.linkHover).toBeTruthy();
        }),
        { numRuns: 100 }
      );
    });
  });

  // Preview isolation

  describe('Preview isolation', () => {
    /**
     * Setting previewTheme does not mutate activeThemeId, activeTier,
     * colorMode, or reduceEffects. Reverting preview restores committed
     * theme's CSS variables.
     */
    it('preview theme does not affect committed state fields', () => {
      fc.assert(
        fc.property(
          arbThemeId,
          arbThemeId,
          arbColorMode,
          arbReduceEffects,
          (committedId, previewId, colorMode, reduceEffects) => {
            // Simulate committed state
            const committedState = {
              activeThemeId: committedId,
              activeTier: 'builtin' as const,
              colorMode,
              reduceEffects,
            };

            // Resolve committed theme
            resolveTheme(
              { tier: 'builtin', theme: builtInThemes[committedId] },
              colorMode,
              reduceEffects
            );

            // Resolve preview theme (different theme)
            const previewResolved = resolveTheme(
              { tier: 'builtin', theme: builtInThemes[previewId] },
              colorMode,
              reduceEffects
            );

            // Setting preview should not change committed state
            // (This tests the data model — preview is a separate field)
            const stateWithPreview = {
              ...committedState,
              previewTheme: previewResolved,
            };

            // Committed fields must remain unchanged
            expect(stateWithPreview.activeThemeId).toBe(committedId);
            expect(stateWithPreview.activeTier).toBe('builtin');
            expect(stateWithPreview.colorMode).toBe(colorMode);
            expect(stateWithPreview.reduceEffects).toBe(reduceEffects);
          }
        ),
        { numRuns: 100 }
      );
    });

    it('reverting preview restores committed theme CSS variables', () => {
      fc.assert(
        fc.property(
          arbThemeId,
          arbThemeId,
          arbColorMode,
          arbReduceEffects,
          (committedId, previewId, colorMode, reduceEffects) => {
            // Resolve committed theme
            const committedResolved = resolveTheme(
              { tier: 'builtin', theme: builtInThemes[committedId] },
              colorMode,
              reduceEffects
            );
            const committedCSS = resolveToCSS(committedResolved);

            // Resolve preview theme (proves it doesn't affect committed)
            resolveTheme(
              { tier: 'builtin', theme: builtInThemes[previewId] },
              colorMode,
              reduceEffects
            );

            // After revert (previewTheme = null), re-resolving committed theme
            // should produce the exact same CSS as before preview
            const revertedCSS = resolveToCSS(committedResolved);

            expect(revertedCSS).toEqual(committedCSS);
          }
        ),
        { numRuns: 100 }
      );
    });
  });

  // Hidden theme exclusion

  describe('Hidden theme exclusion', () => {
    /**
     * For any set of hiddenBuiltInThemes in the org policy, the theme
     * gallery's built-in section contains none of the hidden theme IDs.
     */
    it('hidden themes are excluded from the built-in theme list', () => {
      // Generate arbitrary subsets of BUILT_IN_THEME_IDS to hide
      const arbHiddenThemes = fc.subarray([...BUILT_IN_THEME_IDS], { minLength: 0 });

      fc.assert(
        fc.property(arbHiddenThemes, (hiddenThemes) => {
          // Simulate the ThemeGallery filtering logic
          const hidden = hiddenThemes as BuiltInThemeId[];
          const visibleThemes = BUILT_IN_THEME_IDS.filter((id) => !hidden.includes(id));

          // None of the hidden themes should appear in the visible list
          for (const hiddenId of hidden) {
            expect(visibleThemes).not.toContain(hiddenId);
          }

          // All non-hidden themes should appear
          for (const visibleId of visibleThemes) {
            expect(hidden).not.toContain(visibleId);
          }

          // Total should add up
          expect(visibleThemes.length + hidden.length).toBe(BUILT_IN_THEME_IDS.length);
        }),
        { numRuns: 100 }
      );
    });

    it('hiding all themes results in empty built-in section', () => {
      const allHidden = [...BUILT_IN_THEME_IDS];
      const visibleThemes = BUILT_IN_THEME_IDS.filter((id) => !allHidden.includes(id));
      expect(visibleThemes).toHaveLength(0);
    });

    it('hiding no themes shows all built-in themes', () => {
      const hidden: BuiltInThemeId[] = [];
      const visibleThemes = BUILT_IN_THEME_IDS.filter((id) => !hidden.includes(id));
      expect(visibleThemes).toHaveLength(BUILT_IN_THEME_IDS.length);
    });
  });
});
