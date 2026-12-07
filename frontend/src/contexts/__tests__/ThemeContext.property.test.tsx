/**
 * ThemeContext Property Tests (Migrated to Zustand store hooks)
 *
 * Tests that the Zustand theme store hooks correctly manage theme state,
 * and that the ThemeProvider applies CSS variables to the DOM.
 *
 * Migrated from useTheme() shim to direct Zustand store hooks, and from
 * the retired glass/solid visualMode to the reduceEffects setting.
 */

import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import * as fc from 'fast-check';
import { render, cleanup } from '@testing-library/react';
import { act, renderHook } from '@testing-library/react';

// Mock logger to avoid noise in tests
vi.mock('@/utils/logger', () => ({
  logger: { error: vi.fn(), warn: vi.fn(), info: vi.fn(), debug: vi.fn() },
}));

import { ThemeProvider } from '../ThemeContext';
import {
  useThemeActions,
  useActiveThemeId,
  useColorMode,
  useReduceEffects,
  useIsGlass,
} from '@/stores/themeStore';
import type { ThemeName, ThemeMode } from '@/config/themes';
import type { BuiltInThemeId } from '@/config/theme-types';

const VALID_THEME_NAMES: ThemeName[] = [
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
const VALID_THEME_MODES: ThemeMode[] = ['light', 'dark'];

const arbThemeName: fc.Arbitrary<ThemeName> = fc.constantFrom(...VALID_THEME_NAMES);
const arbThemeMode: fc.Arbitrary<ThemeMode> = fc.constantFrom(...VALID_THEME_MODES);

describe('ThemeContext Property Tests (Store-Backed)', () => {
  beforeEach(() => {
    // Reset store to known state
    const { result } = renderHook(() => useThemeActions());
    act(() => {
      result.current.selectBuiltInTheme('aurora');
      result.current.setColorMode('dark');
      result.current.setReduceEffects(false);
    });
  });

  afterEach(() => {
    cleanup();
  });

  it('store hooks reflect state for any theme × mode combination', () => {
    fc.assert(
      fc.property(arbThemeName, arbThemeMode, (themeName, themeMode) => {
        // Set store state
        const { result: actions } = renderHook(() => useThemeActions());
        act(() => {
          actions.current.selectBuiltInTheme(themeName as BuiltInThemeId);
          actions.current.setColorMode(themeMode);
        });

        // Read back from store hooks
        const { result: activeId } = renderHook(() => useActiveThemeId());
        const { result: colorMode } = renderHook(() => useColorMode());

        expect(activeId.current).toBe(themeName);
        expect(colorMode.current).toBe(themeMode);
      }),
      { numRuns: 100 }
    );
  });

  it('toggleColorMode delegates correctly via store actions', () => {
    const { result: actions } = renderHook(() => useThemeActions());
    const { result: colorMode } = renderHook(() => useColorMode());

    const initialMode = colorMode.current;

    act(() => {
      actions.current.toggleColorMode();
    });

    expect(colorMode.current).toBe(initialMode === 'dark' ? 'light' : 'dark');
  });

  it('selectBuiltInTheme updates activeThemeId via store', () => {
    const { result: actions } = renderHook(() => useThemeActions());

    act(() => {
      actions.current.selectBuiltInTheme('brutalist');
    });

    const { result: themeId } = renderHook(() => useActiveThemeId());
    expect(themeId.current).toBe('brutalist');
  });

  it('setReduceEffects updates reduceEffects and resolved isGlass via store', () => {
    const { result: actions } = renderHook(() => useThemeActions());

    // Aurora is glass-first: reduced effects resolves the solid tier.
    act(() => {
      actions.current.selectBuiltInTheme('aurora');
      actions.current.setReduceEffects(true);
    });

    const { result: reduceEffects } = renderHook(() => useReduceEffects());
    const { result: isGlass } = renderHook(() => useIsGlass());

    expect(reduceEffects.current).toBe(true);
    expect(isGlass.current).toBe(false);

    act(() => {
      actions.current.setReduceEffects(false);
    });

    expect(reduceEffects.current).toBe(false);
    expect(isGlass.current).toBe(true);
  });

  it('solid-first themes are never glass, regardless of reduceEffects', () => {
    const { result: actions } = renderHook(() => useThemeActions());
    const { result: isGlass } = renderHook(() => useIsGlass());

    act(() => {
      actions.current.selectBuiltInTheme('brutalist');
      actions.current.setReduceEffects(false);
    });
    expect(isGlass.current).toBe(false);

    act(() => {
      actions.current.selectBuiltInTheme('classic');
    });
    expect(isGlass.current).toBe(false);
  });

  it('ThemeProvider applies document classes when store state changes', () => {
    const { result: actions } = renderHook(() => useThemeActions());

    act(() => {
      actions.current.selectBuiltInTheme('aurora');
      actions.current.setColorMode('dark');
      actions.current.setReduceEffects(true);
    });

    const { unmount } = render(<ThemeProvider>{null}</ThemeProvider>);

    const root = document.documentElement;
    // ThemeProvider should have applied document classes — reduced effects
    // resolves the solid tier for a glass-first theme.
    expect(root.classList.contains('dark')).toBe(true);
    expect(root.classList.contains('solid')).toBe(true);
    expect(root.classList.contains('aurora')).toBe(true);

    unmount();
  });
});

describe('native control chrome follows the colour mode', () => {
  afterEach(() => {
    cleanup();
    document.documentElement.style.removeProperty('color-scheme');
  });

  /**
   * `color-scheme` is what makes the browser's own date-picker popup, scrollbars and
   * form controls match the theme, so it has to track the colour mode exactly.
   *
   * The picker GLYPH inside our input cannot be driven from here — CSS custom
   * properties do not inherit across the UA shadow boundary, so a variable set on
   * `<html>` never reaches the pseudo-element (verified in Chrome: a literal
   * `invert(1)` inverts it, the same value via `var()` does nothing). It is keyed off
   * the `.dark` class instead, which this asserts is present alongside.
   */
  it.each(['light', 'dark'] as const)('syncs color-scheme and the theme class for %s', (mode) => {
    const { result } = renderHook(() => useThemeActions());
    act(() => {
      result.current.selectBuiltInTheme('aurora');
      result.current.setColorMode(mode);
    });
    render(
      <ThemeProvider>
        <div />
      </ThemeProvider>
    );

    const root = document.documentElement;
    expect(root.style.colorScheme).toBe(mode);
    // The date/time field CSS hangs off this class, so the two must agree.
    expect(root.classList.contains(mode)).toBe(true);
  });
});
