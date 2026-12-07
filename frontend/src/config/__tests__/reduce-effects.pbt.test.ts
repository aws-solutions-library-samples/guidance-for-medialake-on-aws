/**
 * Property-based tests for the Reduce-effects setting.
 *
 * Replaces the retired visual-mode (glass/solid) property suite: glass vs
 * solid is no longer a user-facing mode. Themes own their surface identity
 * (`surfaceStyle`); the user's only effect-related input is `reduceEffects`.
 *
 * Properties tested:
 * - Effect token invariant (reduceEffects=true zeroes blur/grain, opaque
 *   surfaces; glass-first themes keep translucency at full effects)
 * - Palette preservation (reduceEffects never changes semantic colors)
 * - Zustand store round-trip for setReduceEffects
 * - useIsGlass derives from the RESOLVED surface tier
 * - Solid CSS class on root iff the resolved tier is solid
 */

import { describe, it, expect, afterEach } from 'vitest';
import * as fc from 'fast-check';
import { render, act, renderHook } from '@testing-library/react';
import React from 'react';
import { resolveTheme, resolveToCSS } from '@/config/theme-resolver';
import { BUILT_IN_THEME_IDS, type BuiltInThemeId, type ColorMode } from '@/config/theme-types';
import { ThemeProvider } from '@/contexts/ThemeContext';
import { useThemeActions, useReduceEffects, useIsGlass, builtInThemes } from '@/stores/themeStore';

// Arbitraries

const themeIdArb = fc.constantFrom<BuiltInThemeId>(...BUILT_IN_THEME_IDS);
const modeArb = fc.constantFrom<ColorMode>('light', 'dark');
const reduceEffectsArb = fc.boolean();

/** Glass-first themes: no authored solid-first surfaceStyle. */
const GLASS_FIRST_IDS = BUILT_IN_THEME_IDS.filter(
  (id) => builtInThemes[id].surfaceStyle !== 'solid'
);
const glassFirstThemeArb = fc.constantFrom<BuiltInThemeId>(...GLASS_FIRST_IDS);

// Cleanup

afterEach(() => {
  document.documentElement.classList.remove('solid');
  localStorage.clear();
});

// Effect token invariant

describe('Reduce-effects token invariant', () => {
  it('reduceEffects=true produces opaque surfaces, zero blur, no grain, no glow for ALL themes', () => {
    fc.assert(
      fc.property(themeIdArb, modeArb, (themeId, mode) => {
        const resolved = resolveTheme(
          { tier: 'builtin', theme: builtInThemes[themeId] },
          mode,
          true
        );
        const css = resolveToCSS(resolved);

        expect(resolved.visualMode).toBe('solid');
        expect(css['--surface-blur']).toBe('0px');
        expect(css['--surface-elevated-blur']).toBe('0px');
        expect(css['--surface-bg-alpha']).toBe('1');
        expect(css['--surface-border-alpha']).toBe('1');
        expect(css['--surface-saturate']).toBe('100%');
        expect(css['--surface-noise-opacity']).toBe('0');
        expect(css['--color-primary-glow']).toBe('transparent');
      }),
      { numRuns: 100 }
    );
  });

  it('glass-first themes keep translucent, blurred surfaces at full effects', () => {
    fc.assert(
      fc.property(glassFirstThemeArb, modeArb, (themeId, mode) => {
        const resolved = resolveTheme(
          { tier: 'builtin', theme: builtInThemes[themeId] },
          mode,
          false
        );
        const css = resolveToCSS(resolved);

        expect(resolved.visualMode).toBe('glass');
        expect(Number.parseFloat(css['--surface-bg-alpha'])).toBeLessThan(1);
        expect(css['--surface-blur']).not.toBe('0px');
      }),
      { numRuns: 100 }
    );
  });

  it('solid-first themes (classic, studio) resolve solid regardless of reduceEffects', () => {
    for (const id of BUILT_IN_THEME_IDS) {
      if (builtInThemes[id].surfaceStyle !== 'solid') continue;
      for (const mode of ['light', 'dark'] as ColorMode[]) {
        for (const reduce of [false, true]) {
          const resolved = resolveTheme(
            { tier: 'builtin', theme: builtInThemes[id] },
            mode,
            reduce
          );
          expect(resolved.visualMode).toBe('solid');
        }
      }
    }
  });
});

// Palette preservation

describe('reduceEffects preserves the semantic palette', () => {
  it('semantic colors, status colors, and typography are identical with and without reduceEffects', () => {
    fc.assert(
      fc.property(themeIdArb, modeArb, (themeId, mode) => {
        const full = resolveTheme({ tier: 'builtin', theme: builtInThemes[themeId] }, mode, false);
        const reduced = resolveTheme(
          { tier: 'builtin', theme: builtInThemes[themeId] },
          mode,
          true
        );

        expect(reduced.colors).toEqual(full.colors);
        expect(reduced.status).toEqual(full.status);
        expect(reduced.typography).toEqual(full.typography);

        const fullCss = resolveToCSS(full);
        const reducedCss = resolveToCSS(reduced);
        for (const key of [
          '--color-primary',
          '--color-secondary',
          '--color-accent',
          '--color-text',
          '--color-text-secondary',
          '--color-danger',
          '--color-success',
          '--color-warning',
        ]) {
          expect(reducedCss[key]).toBe(fullCss[key]);
        }
      }),
      { numRuns: 100 }
    );
  });
});

// Store round-trip

describe('Reduce-effects store round-trip', () => {
  it('setReduceEffects updates store state correctly', () => {
    fc.assert(
      fc.property(reduceEffectsArb, (value) => {
        document.documentElement.classList.remove('solid');
        localStorage.clear();

        const { result: actions } = renderHook(() => useThemeActions());
        act(() => {
          actions.current.setReduceEffects(value);
        });

        const { result: current } = renderHook(() => useReduceEffects());
        expect(current.current).toBe(value);

        document.documentElement.classList.remove('solid');
        localStorage.clear();
      }),
      { numRuns: 100 }
    );
  });
});

// useIsGlass derives from the RESOLVED tier

describe('useIsGlass correctness', () => {
  it('isGlass equals (resolved tier === glass): theme surfaceStyle and reduceEffects both count', () => {
    fc.assert(
      fc.property(themeIdArb, reduceEffectsArb, (themeId, reduce) => {
        document.documentElement.classList.remove('solid');
        localStorage.clear();

        const { result: actions } = renderHook(() => useThemeActions());
        act(() => {
          actions.current.selectBuiltInTheme(themeId);
          actions.current.setReduceEffects(reduce);
        });

        const expectedGlass = builtInThemes[themeId].surfaceStyle !== 'solid' && !reduce;
        const { result: isGlass } = renderHook(() => useIsGlass());
        expect(isGlass.current).toBe(expectedGlass);

        document.documentElement.classList.remove('solid');
        localStorage.clear();
      }),
      { numRuns: 100 }
    );
  });
});

// Solid CSS class on root iff resolved tier is solid

describe('Solid CSS class on root iff resolved tier is solid', () => {
  it('root has solid class when the resolved tier is solid', () => {
    fc.assert(
      fc.property(themeIdArb, reduceEffectsArb, (themeId, reduce) => {
        // Reset state before each property run
        document.documentElement.classList.remove('solid');
        localStorage.clear();

        const { result: actions } = renderHook(() => useThemeActions());
        act(() => {
          actions.current.selectBuiltInTheme(themeId);
          actions.current.setReduceEffects(reduce);
        });

        const { unmount } = render(React.createElement(ThemeProvider, null, null));

        const expectSolid = builtInThemes[themeId].surfaceStyle === 'solid' || reduce;
        expect(document.documentElement.classList.contains('solid')).toBe(expectSolid);

        unmount();

        document.documentElement.classList.remove('solid');
        localStorage.clear();
      }),
      { numRuns: 100 }
    );
  });
});
