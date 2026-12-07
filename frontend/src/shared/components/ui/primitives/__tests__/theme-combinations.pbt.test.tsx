/**
 * Property-based test: Component rendering across 24 theme combinations.
 *
 * Uses fast-check to generate theme × mode × visualMode combinations
 * and verifies a representative set of components render without errors.
 *
 * For any RAC wrapper or Surface component and any of the
 * 24 theme combinations (6 themes × 2 modes × 2 visual modes), the
 * component shall render without runtime errors.
 */

import { describe, it, expect, beforeEach } from 'vitest';
import { render, cleanup } from '@testing-library/react';
import * as fc from 'fast-check';
import type { ThemeName, ThemeMode } from '@/config/themes';
import { themes } from '@/config/themes';
import { resolveSurfaceTokens, type VisualMode } from '@/config/tokens';
import { Button } from '../Button';
import { Surface } from '../Surface';
import { Input } from '../Input';
import { Badge } from '../Badge';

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
const visualModeArb = fc.constantFrom<VisualMode>('glass', 'solid');

// Helpers

/**
 * Applies surface CSS variables to :root so components that reference
 * them via Tailwind arbitrary values can resolve without errors.
 */
function applyThemeTokens(themeName: ThemeName, mode: ThemeMode, visualMode: VisualMode): void {
  const theme = themes[themeName];
  const tokens = resolveSurfaceTokens(theme, mode, visualMode);
  const root = document.documentElement;

  root.style.setProperty('--surface-bg-rgb', tokens.bgRgb);
  root.style.setProperty('--surface-bg-alpha', String(tokens.bgAlpha));
  root.style.setProperty('--surface-blur', tokens.blur);
  root.style.setProperty('--surface-border-rgb', tokens.borderRgb);
  root.style.setProperty('--surface-border-alpha', String(tokens.borderAlpha));
  root.style.setProperty(
    '--surface-bg',
    `rgba(${tokens.bgRgb.replace(/ /g, ', ')}, ${tokens.bgAlpha})`
  );
  root.style.setProperty(
    '--surface-border',
    `rgba(${tokens.borderRgb.replace(/ /g, ', ')}, ${tokens.borderAlpha})`
  );
  root.style.setProperty('--color-primary', '#3b82f6');

  if (visualMode === 'solid') {
    root.classList.add('solid');
  } else {
    root.classList.remove('solid');
  }
}

// Component rendering across theme combinations

describe('Component rendering across 24 theme combinations', () => {
  beforeEach(() => {
    cleanup();
    // Reset root classes
    document.documentElement.classList.remove('solid');
  });

  /**
   * For any theme × mode × visualMode combination, Button renders
   * without throwing.
   */
  it('Button renders without error in all theme combinations', () => {
    fc.assert(
      fc.property(themeNameArb, modeArb, visualModeArb, (themeName, mode, visualMode) => {
        applyThemeTokens(themeName, mode, visualMode);
        cleanup();

        const { unmount } = render(<Button>Test</Button>);
        const btn = document.querySelector('[class]');
        expect(btn).toBeTruthy();
        unmount();
      }),
      { numRuns: 100 }
    );
  });

  /**
   * For any theme × mode × visualMode combination, Surface renders
   * without throwing.
   */
  it('Surface renders without error in all theme combinations', () => {
    fc.assert(
      fc.property(themeNameArb, modeArb, visualModeArb, (themeName, mode, visualMode) => {
        applyThemeTokens(themeName, mode, visualMode);
        cleanup();

        const { unmount } = render(
          <Surface variant="card" hover>
            <Surface.Body>Content</Surface.Body>
          </Surface>
        );
        expect(document.querySelector('div')).toBeTruthy();
        unmount();
      }),
      { numRuns: 100 }
    );
  });

  /**
   * For any theme × mode × visualMode combination, Input renders
   * without throwing.
   */
  it('Input renders without error in all theme combinations', () => {
    fc.assert(
      fc.property(themeNameArb, modeArb, visualModeArb, (themeName, mode, visualMode) => {
        applyThemeTokens(themeName, mode, visualMode);
        cleanup();

        const { unmount } = render(<Input label="Test" aria-label="Test input" />);
        expect(document.querySelector('input')).toBeTruthy();
        unmount();
      }),
      { numRuns: 100 }
    );
  });

  /**
   * For any theme × mode × visualMode combination, Badge renders
   * without throwing.
   */
  it('Badge renders without error in all theme combinations', () => {
    fc.assert(
      fc.property(themeNameArb, modeArb, visualModeArb, (themeName, mode, visualMode) => {
        applyThemeTokens(themeName, mode, visualMode);
        cleanup();

        const { unmount } = render(<Badge variant="primary">Tag</Badge>);
        expect(document.querySelector('span')).toBeTruthy();
        unmount();
      }),
      { numRuns: 100 }
    );
  });
});
