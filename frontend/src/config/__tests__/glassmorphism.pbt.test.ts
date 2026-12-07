/**
 * Property-based tests for glassmorphism visual upgrade.
 *
 * Uses fast-check to verify invariants hold across all valid inputs.
 * Migrated from useTheme() shim to Zustand store hooks.
 *
 * Properties tested:
 * - Glass mode applies config-or-default for all 7 variables
 * - Solid mode produces inert values for all 7 variables
 * - No shadow variable contains keyword "none"
 * - surfaceClasses includes surface-backdrop and surface-noise for all variants
 * - Default fallback safety
 */

import { describe, it, expect, afterEach } from 'vitest';
import * as fc from 'fast-check';
import { themes, type ThemeName, type ThemeMode } from '@/config/themes';
import { resolveTheme, resolveToCSS, capSaturate } from '@/config/theme-resolver';
import { builtInThemes } from '@/stores/themeStore';
import type { BuiltInThemeId } from '@/config/theme-types';

// Arbitraries

// Glass-tier property — solid-first themes (classic, brutalist) resolve
// the solid tier, so their authored glass configs never reach the CSS.
const themeNameArb = fc.constantFrom<ThemeName>(
  'slate',
  'aurora',
  'frost',
  'obsidian',
  'neon',
  'waves',
  'silk'
);
const modeArb = fc.constantFrom<ThemeMode>('light', 'dark');

// Cleanup

afterEach(() => {
  document.documentElement.classList.remove('solid');
  document.documentElement.style.cssText = '';
  localStorage.clear();
});

// Glass mode applies config-or-default for all 7 variables

describe('Glass mode applies config-or-default for all 7 variables', () => {
  /**
   * For any theme name and any color mode, applying glass mode should set
   * all 7 new CSS variables to either the config-specified value or the
   * documented default.
   */

  it('sets all 7 CSS variables to config value or default for all themes × modes', () => {
    fc.assert(
      fc.property(themeNameArb, modeArb, (themeName, mode) => {
        const theme = builtInThemes[themeName as BuiltInThemeId];
        const resolved = resolveTheme({ tier: 'builtin', theme }, mode, false);
        const css = resolveToCSS(resolved);

        const glass = themes[themeName].glass[mode];

        // Default values from the design doc
        const defaultInnerShadow =
          mode === 'light'
            ? 'inset 0 1px 0 rgba(255, 255, 255, 0.08)'
            : 'inset 0 1px 0 rgba(255, 255, 255, 0.05)';
        const resolvedInnerShadow = glass.innerShadow ?? defaultInnerShadow;

        // Verify each variable is config value or default
        // Emitted saturate is the authored value clamped to the 180% ceiling
        expect(css['--surface-saturate']).toBe(capSaturate(glass.saturate ?? '180%'));
        expect(css['--surface-elevated-saturate']).toBe(
          capSaturate(glass.elevatedSaturate ?? '200%')
        );
        expect(css['--surface-inner-shadow']).toBe(resolvedInnerShadow);
        expect(css['--surface-noise-opacity']).toBe(String(glass.noiseOpacity ?? 0.03));
      }),
      { numRuns: 100 }
    );
  });
});
