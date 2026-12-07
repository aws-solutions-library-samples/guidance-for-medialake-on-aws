/**
 * Tests for the theme resolution pipeline.
 *
 * Covers: resolveTheme(), resolveToCSS(), resolveToCSSmemoized(),
 * deriveTokens(), and the three-tier resolution (builtin, custom, admin).
 */

import { describe, it, expect, beforeEach } from 'vitest';
import * as fc from 'fast-check';
import {
  resolveTheme,
  resolveToCSS,
  resolveToCSSmemoized,
  invalidateResolutionCache,
  applyTokenOverrides,
} from '../theme-resolver';
import { THEME_TOKEN_KEYS } from '../theme-tokens';
import { themes, type ThemeName } from '../themes';
import type {
  BuiltInTheme,
  BuiltInThemeId,
  CustomThemeProfile,
  AdminTheme,
  ColorMode,
} from '../theme-types';
import { BUILT_IN_THEME_IDS } from '../theme-types';
import { COLOR_SCHEMA_PRESETS } from '../theme-presets';

// Helpers

/** Adapt a ThemeConfig to BuiltInTheme (same adapter as themeStore) */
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

const colorModes: ColorMode[] = ['light', 'dark'];
const reduceEffectsOptions: boolean[] = [false, true];

/** Required CSS variable prefixes that must be present in resolveToCSS output */
const REQUIRED_CSS_PREFIXES = [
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
  '--surface-blur',
  '--surface-overlay-bg',
  '--surface-overlay-border',
  '--card-background',
  '--card-border',
  '--entity-person-gradient-from',
  '--panel-background',
  '--dt-row-selected-bg',
  '--dt-header-bg',
  '--font-display',
  '--font-body',
];

// Tests

describe('Theme Resolution Pipeline', () => {
  beforeEach(() => {
    invalidateResolutionCache();
  });

  describe('resolveTheme — built-in themes', () => {
    it('resolves all built-in themes × 2 color modes × reduceEffects on/off without errors', () => {
      for (const id of BUILT_IN_THEME_IDS) {
        for (const cm of colorModes) {
          for (const reduce of reduceEffectsOptions) {
            const result = resolveTheme({ tier: 'builtin', theme: builtInThemes[id] }, cm, reduce);
            expect(result).toBeDefined();
            expect(result.id).toBe(id);
            expect(result.tier).toBe('builtin');
            expect(result.colorMode).toBe(cm);
            expect(result.reduceEffects).toBe(reduce);
            // Themes own their surface identity: solid-first themes and
            // reduced-effects sessions resolve the solid tier.
            const expectedTier =
              builtInThemes[id].surfaceStyle === 'solid' || reduce ? 'solid' : 'glass';
            expect(result.visualMode).toBe(expectedTier);
            expect(result.colors.primary).toBeTruthy();
            expect(result.colors.text).toBeTruthy();
          }
        }
      }
    });

    it('reduceEffects zeroes blur and grain without changing the semantic palette', () => {
      for (const id of BUILT_IN_THEME_IDS) {
        for (const cm of colorModes) {
          const full = resolveTheme({ tier: 'builtin', theme: builtInThemes[id] }, cm, false);
          const reduced = resolveTheme({ tier: 'builtin', theme: builtInThemes[id] }, cm, true);

          // Same palette — reduceEffects never touches semantic colors.
          expect(reduced.colors).toEqual(full.colors);
          expect(reduced.status).toEqual(full.status);

          const css = resolveToCSS(reduced);
          expect(css['--surface-blur']).toBe('0px');
          expect(css['--surface-elevated-blur']).toBe('0px');
          expect(css['--surface-saturate']).toBe('100%');
          expect(css['--surface-noise-opacity']).toBe('0');
          expect(css['--surface-bg-alpha']).toBe('1');
          // Glow removed.
          expect(css['--color-primary-glow']).toBe('transparent');
          // Semantic tokens identical to the full-effects resolution.
          const fullCss = resolveToCSS(full);
          expect(css['--color-primary']).toBe(fullCss['--color-primary']);
          expect(css['--color-text']).toBe(fullCss['--color-text']);
          expect(css['--color-danger']).toBe(fullCss['--color-danger']);
        }
      }
    });

    it('classic is solid-first: zero blur, opaque surfaces, flat preset with or without reduceEffects', () => {
      for (const cm of colorModes) {
        for (const reduce of reduceEffectsOptions) {
          const resolved = resolveTheme(
            { tier: 'builtin', theme: builtInThemes.classic },
            cm,
            reduce
          );
          // Identity is always the solid tier.
          expect(resolved.visualMode).toBe('solid');
          expect(resolved.backgroundPresetId).toBe('auto-solid');

          const css = resolveToCSS(resolved);
          expect(css['--surface-blur']).toBe('0px');
          expect(css['--surface-elevated-blur']).toBe('0px');
          expect(css['--surface-saturate']).toBe('100%');
          expect(css['--surface-noise-opacity']).toBe('0');
          // Opaque solid surfaces — hex, not translucent rgba.
          expect(css['--surface-bg']).toMatch(/^#/);
          expect(css['--surface-bg-alpha']).toBe('1');
        }
      }
    });

    it('classic palette is monochrome + single blue accent family', () => {
      const { colors } = builtInThemes.classic;
      // One restrained accent family: primary and accent are both blues.
      expect(colors.light.primary).toBe('#3b82f6');
      expect(colors.light.accent).toBe('#2563eb');
      expect(colors.dark.accent).toBe('#60a5fa');
      // Near-black dark neutrals, high-contrast text.
      expect(colors.dark.background).toBe('#0a0a10');
      expect(colors.dark.surface).toBe('#101014');
      expect(colors.light.text).toBe('#111111');
    });

    it('Brutalist is solid-first: full and reduced effects resolve identical surface tokens', () => {
      const brutalistFull = resolveTheme(
        { tier: 'builtin', theme: builtInThemes.brutalist },
        'dark',
        false
      );
      const brutalistReduced = resolveTheme(
        { tier: 'builtin', theme: builtInThemes.brutalist },
        'dark',
        true
      );
      // Solid-first: the tier never changes, only the reduceEffects flag.
      expect(brutalistFull.visualMode).toBe('solid');
      expect(brutalistReduced.visualMode).toBe('solid');
      expect(brutalistFull.colors).toEqual(brutalistReduced.colors);
      expect(brutalistFull.card).toEqual(brutalistReduced.card);
      expect(brutalistFull.panel).toEqual(brutalistReduced.panel);
    });
  });

  describe('resolveTheme — custom profiles', () => {
    it('applies palette tokenOverrides onto base theme and recomputes accents', () => {
      const profile: CustomThemeProfile = {
        id: 'test-profile-1',
        name: 'Test Profile',
        baseThemeId: 'aurora',
        backgroundPresetId: 'aurora-gradient',
        colorMode: 'dark',
        // Corporate-blue preset, folded into overrides by the editor
        tokenOverrides: { '--color-primary': '#1e40af' },
        isFavorite: false,
        lastUsedAt: new Date().toISOString(),
        createdAt: new Date().toISOString(),
        updatedAt: new Date().toISOString(),
      };

      const result = resolveTheme({ tier: 'custom', profile, builtInThemes }, 'dark', false);

      expect(result.tier).toBe('custom');
      expect(result.id).toBe('test-profile-1');
      expect(result.colors.primary).toBe('#1e40af');
      // Card selectedRing should be derived from new primary
      expect(result.card.selectedRing).toBe('#1e40af');
    });

    it('applies multiple palette overrides (accent-pair style)', () => {
      const profile: CustomThemeProfile = {
        id: 'test-profile-2',
        name: 'Accent Test',
        baseThemeId: 'neon',
        backgroundPresetId: 'neon-city',
        colorMode: 'light',
        // Teal-amber accent pair, folded into overrides by the editor
        tokenOverrides: { '--color-primary': '#14b8a6', '--color-accent': '#f59e0b' },
        isFavorite: false,
        lastUsedAt: new Date().toISOString(),
        createdAt: new Date().toISOString(),
        updatedAt: new Date().toISOString(),
      };

      const result = resolveTheme({ tier: 'custom', profile, builtInThemes }, 'light', false);

      expect(result.colors.primary).toBe('#14b8a6');
      expect(result.colors.accent).toBe('#f59e0b');
      // The profile inherits its base theme's surface tier.
      expect(result.visualMode).toBe('glass');
    });

    it('falls back to aurora if base theme not found', () => {
      const profile: CustomThemeProfile = {
        id: 'bad-base',
        name: 'Bad Base',
        baseThemeId: 'nonexistent' as BuiltInThemeId,
        backgroundPresetId: 'aurora-gradient',
        colorMode: 'dark',
        tokenOverrides: {},
        isFavorite: false,
        lastUsedAt: new Date().toISOString(),
        createdAt: new Date().toISOString(),
        updatedAt: new Date().toISOString(),
      };

      const result = resolveTheme({ tier: 'custom', profile, builtInThemes }, 'dark', false);

      // Should fall back to aurora
      expect(result.colors.primary).toBe(builtInThemes.aurora.colors.dark.primary);
    });
  });

  describe('resolveTheme — admin themes', () => {
    it('resolves base theme + tokenOverrides', () => {
      const adminTheme: AdminTheme = {
        id: 'admin-1',
        tenantId: 'tenant-1',
        name: 'Admin Theme',
        baseThemeId: 'aurora',
        backgroundPresetId: 'aurora-gradient',
        tokenOverrides: {},
        isPublished: true,
        isDefault: false,
        createdBy: 'admin',
        createdAt: new Date().toISOString(),
        updatedAt: new Date().toISOString(),
      };

      const result = resolveTheme({ tier: 'admin', adminTheme, builtInThemes }, 'dark', false);

      expect(result.tier).toBe('admin');
      expect(result.id).toBe('admin-1');
    });
  });

  describe('applyTokenOverrides', () => {
    const base = () =>
      resolveTheme({ tier: 'builtin', theme: builtInThemes.aurora }, 'dark', false);

    it('overrides field-backed tokens on the ResolvedTheme', () => {
      const result = applyTokenOverrides(base(), {
        '--color-primary': '#123456',
        '--card-background': 'rgba(1, 2, 3, 0.5)',
        '--panel-background': '#0a0a0a',
        '--dt-header-bg': '#111111',
        '--font-heading-weight': '900',
      });

      expect(result.colors.primary).toBe('#123456');
      expect(result.card.background).toBe('rgba(1, 2, 3, 0.5)');
      expect(result.panel.background).toBe('#0a0a0a');
      expect(result.dataTable.headerBg).toBe('#111111');
      expect(result.typography.headingWeight).toBe(900);
    });

    it('ignores (logs + skips) keys not in THEME_TOKEN_KEYS', () => {
      const baseTheme = base();
      const result = applyTokenOverrides(baseTheme, {
        '--panel-bg': '#ff0000', // the classic drift typo
        '--custom-token': 'nope',
        '--totally-made-up': '#fff',
      });

      // Nothing changed — unknown keys have no effect on ResolvedTheme
      expect(result.colors).toEqual(baseTheme.colors);
      expect(result.panel).toEqual(baseTheme.panel);
      expect(result.cssVarOverrides).toBeUndefined();
      // And nothing leaks into the CSS output
      const css = resolveToCSS(result);
      expect(css['--panel-bg']).toBeUndefined();
      expect(css['--custom-token']).toBeUndefined();
    });

    it('routes derived-token overrides through cssVarOverrides to the CSS output', () => {
      const result = applyTokenOverrides(base(), {
        '--color-primary-hover': '#abcdef',
        '--surface-blur': '10px',
      });

      expect(result.cssVarOverrides).toEqual({
        '--color-primary-hover': '#abcdef',
        '--surface-blur': '10px',
      });
      const css = resolveToCSS(result);
      expect(css['--color-primary-hover']).toBe('#abcdef');
      expect(css['--surface-blur']).toBe('10px');
    });

    it('recomputes primary-derived accents unless explicitly overridden', () => {
      const result = applyTokenOverrides(base(), { '--color-primary': '#1e40af' });
      expect(result.card.selectedRing).toBe('#1e40af');
      expect(result.dataTable.sortColor).toBe('#1e40af');

      const explicit = applyTokenOverrides(base(), {
        '--color-primary': '#1e40af',
        '--dt-sort-color': '#00ff00',
      });
      expect(explicit.dataTable.sortColor).toBe('#00ff00');
    });

    it('returns the base resolved theme untouched for empty overrides', () => {
      const baseTheme = base();
      expect(applyTokenOverrides(baseTheme, {})).toBe(baseTheme);
    });
  });

  describe('resolveToCSS', () => {
    it('produces all required CSS variables for every theme × mode × reduceEffects combination', () => {
      for (const id of BUILT_IN_THEME_IDS) {
        for (const cm of colorModes) {
          for (const reduce of reduceEffectsOptions) {
            const resolved = resolveTheme(
              { tier: 'builtin', theme: builtInThemes[id] },
              cm,
              reduce
            );
            const css = resolveToCSS(resolved);

            for (const prefix of REQUIRED_CSS_PREFIXES) {
              expect(
                css[prefix],
                `Missing ${prefix} for ${id}/${cm}/reduce=${reduce}`
              ).toBeTruthy();
            }
          }
        }
      }
    });

    /**
     * The overlay tier's whole reason to exist. A floating panel on the canvas
     * sits over another NODE, not over the page, so it cannot borrow the page
     * background for legibility the way the glass tiers do — at 12% alpha the
     * node behind it reads straight through its text. Opacity is therefore an
     * invariant of the tier, not a property of any one theme.
     */
    it('emits an OPAQUE overlay tier for every theme × mode × reduceEffects', () => {
      for (const id of BUILT_IN_THEME_IDS) {
        for (const cm of colorModes) {
          for (const reduce of reduceEffectsOptions) {
            const css = resolveToCSS(
              resolveTheme({ tier: 'builtin', theme: builtInThemes[id] }, cm, reduce)
            );
            const bg = css['--surface-overlay-bg'];
            const where = `${id}/${cm}/reduce=${reduce}`;

            // A hex value is opaque by construction; an rgba() one must say 1.
            const alpha = bg.startsWith('#')
              ? 1
              : Number(/[\d.]+\s*\)$/.exec(bg)?.[0].slice(0, -1));
            expect(alpha, `--surface-overlay-bg is translucent for ${where}: ${bg}`).toBe(1);
          }
        }
      }
    });

    it('emits exactly the THEME_TOKEN_KEYS registry (completeness invariant)', () => {
      const resolved = resolveTheme(
        { tier: 'builtin', theme: builtInThemes.aurora },
        'dark',
        false
      );
      const emitted = new Set(Object.keys(resolveToCSS(resolved)));
      const registry = new Set(THEME_TOKEN_KEYS);

      const missingFromRegistry = [...emitted].filter((k) => !registry.has(k));
      const missingFromEmission = [...registry].filter((k) => !emitted.has(k));
      expect(missingFromRegistry, 'emitted but not in THEME_TOKEN_KEYS').toEqual([]);
      expect(missingFromEmission, 'in THEME_TOKEN_KEYS but never emitted').toEqual([]);
    });

    it('no undefined or empty values in output', () => {
      const resolved = resolveTheme(
        { tier: 'builtin', theme: builtInThemes.aurora },
        'dark',
        false
      );
      const css = resolveToCSS(resolved);

      for (const [key, value] of Object.entries(css)) {
        expect(value, `${key} should not be undefined`).toBeDefined();
        expect(value, `${key} should not be empty`).not.toBe('');
      }
    });
  });

  describe('Property-based: exhaustive theme × palette-override × mode × reduceEffects', () => {
    const arbThemeId = fc.constantFrom(...BUILT_IN_THEME_IDS);
    const arbColorMode = fc.constantFrom<ColorMode>('light', 'dark');
    const arbReduceEffects = fc.boolean();
    // Preset palettes now enter as editor-produced token overrides
    const arbPaletteOverrides = fc.constantFrom(
      ...COLOR_SCHEMA_PRESETS.map(
        (s): Record<string, string> =>
          s.id === 'default' || !s.colors.primary
            ? {}
            : {
                '--color-primary': s.colors.primary,
                '--color-secondary': s.colors.secondary,
                '--color-accent': s.colors.accent,
              }
      )
    );

    it('any built-in theme + any palette override + any mode = valid ResolvedTheme', () => {
      fc.assert(
        fc.property(
          arbThemeId,
          arbPaletteOverrides,
          arbColorMode,
          arbReduceEffects,
          (themeId, tokenOverrides, colorMode, reduceEffects) => {
            const profile: CustomThemeProfile = {
              id: `prop-${themeId}`,
              name: 'Property Test',
              baseThemeId: themeId,
              backgroundPresetId: builtInThemes[themeId].defaultBackground,
              colorMode,
              tokenOverrides,
              isFavorite: false,
              lastUsedAt: new Date().toISOString(),
              createdAt: new Date().toISOString(),
              updatedAt: new Date().toISOString(),
            };

            const resolved = resolveTheme(
              { tier: 'custom', profile, builtInThemes },
              colorMode,
              reduceEffects
            );

            // Must produce valid ResolvedTheme
            expect(resolved.colors.primary).toBeTruthy();
            expect(resolved.colors.text).toBeTruthy();
            expect(resolved.colors.background).toBeTruthy();

            // Must produce valid CSS
            const css = resolveToCSS(resolved);
            expect(Object.keys(css).length).toBeGreaterThan(50);

            // No undefined values
            for (const value of Object.values(css)) {
              expect(value).toBeDefined();
              expect(value).not.toBe('');
              expect(value).not.toBe('undefined');
            }
          }
        ),
        { numRuns: 100 }
      );
    });
  });

  describe('resolveToCSSmemoized', () => {
    it('returns cached result for same input', () => {
      const resolved = resolveTheme(
        { tier: 'builtin', theme: builtInThemes.aurora },
        'dark',
        false
      );

      const first = resolveToCSSmemoized(resolved);
      const second = resolveToCSSmemoized(resolved);

      expect(first).toBe(second); // Same reference
    });

    it('returns different result after cache invalidation', () => {
      const resolved = resolveTheme(
        { tier: 'builtin', theme: builtInThemes.aurora },
        'dark',
        false
      );

      const first = resolveToCSSmemoized(resolved);
      invalidateResolutionCache();
      const second = resolveToCSSmemoized(resolved);

      expect(first).not.toBe(second); // Different reference
      expect(first).toEqual(second); // Same content
    });
  });
});
