/**
 * Property-based tests for the token system and surface utility.
 *
 * Uses fast-check to verify invariants hold across all valid inputs.
 *
 * Properties tested:
 * - Token resolution completeness (all 24 combinations)
 * - surfaceClasses() output invariants
 * - parseRgba format correctness
 * - parseHex format correctness
 */

import { describe, it, expect } from 'vitest';
import * as fc from 'fast-check';
import { themes, type ThemeName, type ThemeMode } from '@/config/themes';
import { resolveSurfaceTokens, parseRgba, parseHex, type VisualMode } from '@/config/tokens';
import { surfaceClasses, type SurfaceVariant } from '@/config/surface';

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
const variantArb = fc.constantFrom<SurfaceVariant>(
  'card',
  'panel',
  'modal',
  'overlay',
  'tooltip',
  'dropdown',
  'input',
  'raised'
);

/**
 * Tiers with no hover treatment BY DESIGN: `input` is a static recessed well,
 * and `overlay`/`tooltip` are not hoverable at all — they exist because the
 * pointer is somewhere else, so a hover style on them could never be seen.
 */
const NON_INTERACTIVE_VARIANTS: SurfaceVariant[] = ['input', 'overlay', 'tooltip'];
const roundedArb = fc.constantFrom<'sm' | 'md' | 'lg' | 'xl' | '2xl' | 'full'>(
  'sm',
  'md',
  'lg',
  'xl',
  '2xl',
  'full'
);

const RGB_PATTERN = /^\d+ \d+ \d+$/;

// Token Resolution Completeness

describe('Token resolution completeness', () => {
  /**
   * For all 24 combinations of theme × mode × visualMode,
   * resolveSurfaceTokens() returns a SurfaceTokens object with all
   * fields populated (non-empty strings, valid numbers).
   */
  it('all fields are populated for every theme × mode × visualMode combination', () => {
    fc.assert(
      fc.property(themeNameArb, modeArb, visualModeArb, (themeName, mode, visualMode) => {
        const theme = themes[themeName];
        const tokens = resolveSurfaceTokens(theme, mode, visualMode);

        // String fields are non-empty
        expect(tokens.bgRgb).toBeTruthy();
        expect(tokens.bgRgb).toMatch(RGB_PATTERN);
        expect(tokens.borderRgb).toBeTruthy();
        expect(tokens.borderRgb).toMatch(RGB_PATTERN);
        expect(tokens.shadowRgb).toBeTruthy();
        expect(tokens.shadowRgb).toMatch(RGB_PATTERN);
        expect(tokens.blur).toBeTruthy();

        // Numeric fields are finite numbers
        expect(Number.isFinite(tokens.bgAlpha)).toBe(true);
        expect(Number.isFinite(tokens.borderAlpha)).toBe(true);
        expect(Number.isFinite(tokens.shadowAlpha)).toBe(true);
        expect(Number.isFinite(tokens.hoverBgAlpha)).toBe(true);
        expect(Number.isFinite(tokens.hoverBorderAlpha)).toBe(true);

        // Alpha values are in [0, 1]
        expect(tokens.bgAlpha).toBeGreaterThanOrEqual(0);
        expect(tokens.bgAlpha).toBeLessThanOrEqual(1);
        expect(tokens.borderAlpha).toBeGreaterThanOrEqual(0);
        expect(tokens.borderAlpha).toBeLessThanOrEqual(1);
        expect(tokens.shadowAlpha).toBeGreaterThanOrEqual(0);
        expect(tokens.shadowAlpha).toBeLessThanOrEqual(1);
      }),
      { numRuns: 100 }
    );
  });
});

// surfaceClasses() Output Invariants

describe('surfaceClasses() output invariants', () => {
  /**
   * For all valid variant and options combinations:
   * - Returns a non-empty string
   * - Contains 'border' and a transition utility
   *
   * Note: `input`, `raised` and `overlay` use a targeted `transition-[...]` list
   * rather than `transition-all`. See NON_INTERACTIVE_VARIANTS for the tiers
   * that carry no hover treatment by design.
   */
  it('returns non-empty string with border and a transition for all variant × options', () => {
    fc.assert(
      fc.property(variantArb, fc.boolean(), roundedArb, (variant, hover, rounded) => {
        const result = surfaceClasses(variant, { hover, rounded });

        expect(result.length).toBeGreaterThan(0);
        expect(result).toContain('border');
        expect(result).toMatch(/transition-/);
      }),
      { numRuns: 200 }
    );
  });

  it('includes hover classes when hover is true (except non-interactive tiers)', () => {
    fc.assert(
      fc.property(variantArb, roundedArb, (variant, rounded) => {
        const result = surfaceClasses(variant, { hover: true, rounded });

        if (NON_INTERACTIVE_VARIANTS.includes(variant)) {
          expect(result).not.toContain('hover:');
        } else {
          expect(result).toContain('hover:');
        }
      }),
      { numRuns: 100 }
    );
  });
});

// parseRgba Format

describe('parseRgba output format', () => {
  /**
   * For all valid rgba strings (R,G,B in 0-255, A in 0-1):
   * - Output rgb matches pattern ^\d+ \d+ \d+$
   * - Output alpha is between 0 and 1 inclusive
   */
  it('produces valid rgb and alpha for all generated rgba strings', () => {
    // Use integer-based alpha (0-100) mapped to 2-decimal float to avoid
    // floating-point representation issues in the rgba string round-trip.
    const alphaArb = fc.integer({ min: 0, max: 100 }).map((n) => n / 100);

    fc.assert(
      fc.property(
        fc.integer({ min: 0, max: 255 }),
        fc.integer({ min: 0, max: 255 }),
        fc.integer({ min: 0, max: 255 }),
        alphaArb,
        (r, g, b, a) => {
          const input = `rgba(${r}, ${g}, ${b}, ${a})`;
          const result = parseRgba(input);

          expect(result.rgb).toMatch(RGB_PATTERN);
          expect(result.alpha).toBeGreaterThanOrEqual(0);
          expect(result.alpha).toBeLessThanOrEqual(1);

          // Verify channel values are preserved
          const [pr, pg, pb] = result.rgb.split(' ').map(Number);
          expect(pr).toBe(r);
          expect(pg).toBe(g);
          expect(pb).toBe(b);
        }
      ),
      { numRuns: 200 }
    );
  });
});

// parseHex Format

describe('parseHex output format', () => {
  /**
   * For all valid 6-digit hex strings:
   * - Output matches pattern ^\d+ \d+ \d+$
   * - Each channel is between 0 and 255
   */
  it('produces valid space-separated RGB for all generated hex strings', () => {
    // Build a 6-char hex string from 3 integer channels
    const hexColorArb = fc
      .tuple(
        fc.integer({ min: 0, max: 255 }),
        fc.integer({ min: 0, max: 255 }),
        fc.integer({ min: 0, max: 255 })
      )
      .map(([r, g, b]) => {
        const toHex = (n: number) => n.toString(16).padStart(2, '0');
        return `#${toHex(r)}${toHex(g)}${toHex(b)}`;
      });

    fc.assert(
      fc.property(hexColorArb, (hex) => {
        const result = parseHex(hex);

        expect(result).toMatch(RGB_PATTERN);

        const channels = result.split(' ').map(Number);
        expect(channels).toHaveLength(3);
        for (const ch of channels) {
          expect(ch).toBeGreaterThanOrEqual(0);
          expect(ch).toBeLessThanOrEqual(255);
        }
      }),
      { numRuns: 200 }
    );
  });
});
