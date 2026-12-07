/**
 * Property-based tests for theme solid config completeness and opacity.
 *
 * Uses fast-check to verify that all 6 themes define complete, opaque
 * solid configurations for both light and dark modes.
 *
 * Properties tested:
 * - Theme solid config completeness and opacity
 */

import { describe, it, expect } from 'vitest';
import * as fc from 'fast-check';
import { themes, type ThemeName, type ThemeMode } from '@/config/themes';

// Arbitraries

const themeNameArb = fc.constantFrom<ThemeName>(
  'classic',
  'slate',
  'aurora',
  'frost',
  'obsidian',
  'neon',
  'waves',
  'silk',
  'brutalist'
);
const modeArb = fc.constantFrom<ThemeMode>('light', 'dark');

// Hex color pattern: # followed by exactly 6 hex digits (no alpha)
const HEX_PATTERN = /^#[0-9a-fA-F]{6}$/;

// Theme Solid Config Completeness and Opacity

describe('Theme solid config completeness and opacity', () => {
  /**
   * For all 6 themes, solid.light and solid.dark must both be defined,
   * and background/border values must be fully opaque hex colors.
   */
  it('every theme has solid.light and solid.dark defined', () => {
    fc.assert(
      fc.property(themeNameArb, (themeName) => {
        const theme = themes[themeName];

        expect(theme.solid).toBeDefined();
        expect(theme.solid.light).toBeDefined();
        expect(theme.solid.dark).toBeDefined();
      }),
      { numRuns: 100 }
    );
  });

  it('background and border are valid opaque hex colors for all themes and modes', () => {
    fc.assert(
      fc.property(themeNameArb, modeArb, (themeName, mode) => {
        const solid = themes[themeName].solid[mode];

        expect(solid.background).toMatch(HEX_PATTERN);
        expect(solid.border).toMatch(HEX_PATTERN);
      }),
      { numRuns: 100 }
    );
  });

  it('hoverBackground and hoverBorder are non-empty strings for all themes and modes', () => {
    fc.assert(
      fc.property(themeNameArb, modeArb, (themeName, mode) => {
        const solid = themes[themeName].solid[mode];

        expect(typeof solid.hoverBackground).toBe('string');
        expect(solid.hoverBackground.length).toBeGreaterThan(0);
        expect(typeof solid.hoverBorder).toBe('string');
        expect(solid.hoverBorder.length).toBeGreaterThan(0);
      }),
      { numRuns: 100 }
    );
  });

  it('shadow is a non-empty string for all themes and modes', () => {
    fc.assert(
      fc.property(themeNameArb, modeArb, (themeName, mode) => {
        const solid = themes[themeName].solid[mode];

        expect(typeof solid.shadow).toBe('string');
        expect(solid.shadow.length).toBeGreaterThan(0);
      }),
      { numRuns: 100 }
    );
  });

  it('background and border do not contain rgba (ensuring full opacity)', () => {
    fc.assert(
      fc.property(themeNameArb, modeArb, (themeName, mode) => {
        const solid = themes[themeName].solid[mode];

        expect(solid.background).not.toContain('rgba');
        expect(solid.border).not.toContain('rgba');
      }),
      { numRuns: 100 }
    );
  });
});
