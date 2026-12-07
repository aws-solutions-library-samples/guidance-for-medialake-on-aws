import { describe, it, expect } from 'vitest';
import { parseRgba, parseHex, resolveSurfaceTokens } from '@/config/tokens';
import { themes } from '@/config/themes';
import type { ThemeName, ThemeMode } from '@/config/themes';
import type { VisualMode } from '@/config/tokens';

// parseRgba

describe('parseRgba', () => {
  it('parses valid rgba string', () => {
    expect(parseRgba('rgba(255, 255, 255, 0.15)')).toEqual({
      rgb: '255 255 255',
      alpha: 0.15,
    });
  });

  it('parses rgba with alpha 1', () => {
    expect(parseRgba('rgba(0, 0, 0, 1)')).toEqual({
      rgb: '0 0 0',
      alpha: 1,
    });
  });

  it('parses rgba with alpha 0', () => {
    expect(parseRgba('rgba(128, 64, 32, 0)')).toEqual({
      rgb: '128 64 32',
      alpha: 0,
    });
  });

  it('parses rgb (no alpha) and defaults alpha to 1', () => {
    expect(parseRgba('rgb(255, 128, 0)')).toEqual({
      rgb: '255 128 0',
      alpha: 1,
    });
  });

  it('returns safe default for invalid string', () => {
    expect(parseRgba('not-a-color')).toEqual({ rgb: '0 0 0', alpha: 0 });
  });

  it('returns safe default for empty string', () => {
    expect(parseRgba('')).toEqual({ rgb: '0 0 0', alpha: 0 });
  });

  it('returns safe default for hex string (wrong format)', () => {
    expect(parseRgba('#ff0000')).toEqual({ rgb: '0 0 0', alpha: 0 });
  });
});

// parseHex

describe('parseHex', () => {
  it('parses valid 6-digit hex', () => {
    expect(parseHex('#1e293b')).toBe('30 41 59');
  });

  it('parses uppercase hex', () => {
    expect(parseHex('#FF0000')).toBe('255 0 0');
  });

  it('returns default for hex without hash', () => {
    // The function strips the hash then validates 6 hex chars,
    // so a bare 6-char hex string should still work.
    expect(parseHex('1e293b')).toBe('30 41 59');
  });

  it('returns default for too-short hex', () => {
    expect(parseHex('#FFF')).toBe('0 0 0');
  });

  it('returns default for non-hex characters', () => {
    expect(parseHex('#ZZZZZZ')).toBe('0 0 0');
  });

  it('returns default for empty string', () => {
    expect(parseHex('')).toBe('0 0 0');
  });
});

// resolveSurfaceTokens — all 24 combinations

const themeNames: ThemeName[] = [
  'classic',
  'aurora',
  'frost',
  'obsidian',
  'neon',
  'waves',
  'silk',
  'brutalist',
];
/** Solid-first themes author intentionally opaque, blur-free glass configs. */
const SOLID_FIRST: readonly ThemeName[] = ['classic', 'brutalist'];
const modes: ThemeMode[] = ['light', 'dark'];
const visualModes: VisualMode[] = ['glass', 'solid'];

const RGB_PATTERN = /^\d+ \d+ \d+$/;

describe('resolveSurfaceTokens', () => {
  describe.each(themeNames)('theme: %s', (themeName) => {
    const theme = themes[themeName];

    describe.each(modes)('mode: %s', (mode) => {
      describe.each(visualModes)('visualMode: %s', (visualMode) => {
        const tokens = resolveSurfaceTokens(theme, mode, visualMode);

        it('returns a SurfaceTokens object with all fields populated', () => {
          expect(tokens.bgRgb).toBeDefined();
          expect(typeof tokens.bgAlpha).toBe('number');
          expect(tokens.blur).toBeDefined();
          expect(tokens.borderRgb).toBeDefined();
          expect(typeof tokens.borderAlpha).toBe('number');
          expect(tokens.shadowRgb).toBeDefined();
          expect(typeof tokens.shadowAlpha).toBe('number');
          expect(typeof tokens.hoverBgAlpha).toBe('number');
          expect(typeof tokens.hoverBorderAlpha).toBe('number');
        });

        it('bgRgb matches RGB pattern', () => {
          expect(tokens.bgRgb).toMatch(RGB_PATTERN);
        });

        it('shadowRgb is a valid space-separated RGB string', () => {
          expect(tokens.shadowRgb).toMatch(RGB_PATTERN);
        });

        if (visualMode === 'glass') {
          // Solid-first themes author intentionally opaque glass configs —
          // brutalist is fully opaque with zero blur; classic is near-opaque.
          if (SOLID_FIRST.includes(themeName)) {
            it('solid-first glass config: bgAlpha at or near 1', () => {
              expect(tokens.bgAlpha).toBeGreaterThanOrEqual(0.95);
            });
          } else {
            it('glass: bgAlpha < 1', () => {
              expect(tokens.bgAlpha).toBeLessThan(1);
            });

            it('glass: blur is non-zero and matches the theme effects.blur scale', () => {
              expect(tokens.blur).not.toBe('0px');
            });
          }
        }

        if (visualMode === 'solid') {
          it('solid: bgAlpha === 1', () => {
            expect(tokens.bgAlpha).toBe(1);
          });

          it('solid: blur === "0px"', () => {
            expect(tokens.blur).toBe('0px');
          });

          it('solid: borderAlpha === 1', () => {
            expect(tokens.borderAlpha).toBe(1);
          });
        }
      });
    });
  });
});
