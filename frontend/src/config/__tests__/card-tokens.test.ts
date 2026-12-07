/**
 * Card extension tokens — WCAG AA + shape guarantees.
 *
 * Validates, for every built-in theme × color mode, that the tokens emitted
 * by deriveCardExtensionTokens() via resolveToCSS():
 * 1. Are all present (16 vars)
 * 2. Have status-chip text colors meeting AA (≥ 4.5:1) against the theme
 *    background — the alpha'd chip fill composites over the card/page
 *    background, so the page background is the worst-case surface
 * 3. Have translucent (rgba) chip/track fills and hex text colors
 * 4. Are pure/deterministic (same input ⇒ same output)
 */

import { describe, it, expect } from 'vitest';
import {
  deriveCardExtensionTokens,
  contrastRatio,
  resolveTheme,
  resolveToCSS,
  applyTokenOverrides,
} from '../theme-resolver';
import { builtInThemes } from '@/stores/themeStore';
import type { BuiltInThemeId, ColorMode } from '../theme-types';
import { BUILT_IN_THEME_IDS } from '../theme-types';

const AA_TEXT = 4.5;
const MODES: ColorMode[] = ['light', 'dark'];

const CHIP_KINDS = ['restricted', 'processing', 'failed', 'pending'] as const;

const ALL_CARD_EXTENSION_VARS = [
  ...CHIP_KINDS.flatMap((kind) => [`--card-status-${kind}-bg`, `--card-status-${kind}-text`]),
  '--card-progress-track',
  '--card-progress-fill',
  '--card-actionbar-bg',
  '--card-actionbar-border',
  '--card-actionbar-icon',
  '--card-actionbar-icon-active',
  '--card-metadata-label',
  '--card-metadata-value',
];

describe('Card extension tokens', () => {
  describe.each(BUILT_IN_THEME_IDS)('theme: %s', (id: BuiltInThemeId) => {
    describe.each(MODES)('mode: %s', (mode) => {
      const resolved = resolveTheme({ tier: 'builtin', theme: builtInThemes[id] }, mode, false);
      const css = resolveToCSS(resolved);

      it('resolveToCSS exposes all 16 card extension vars', () => {
        for (const key of ALL_CARD_EXTENSION_VARS) {
          expect(css[key], `${id}/${mode}: ${key}`).toBeTruthy();
        }
      });

      it.each(CHIP_KINDS)('status chip "%s" text meets WCAG AA on the theme background', (kind) => {
        const text = css[`--card-status-${kind}-text`];
        expect(text).toMatch(/^#[0-9a-f]{6}$/i);
        expect(
          contrastRatio(text, resolved.colors.background),
          `${id}/${mode}: --card-status-${kind}-text vs background`
        ).toBeGreaterThanOrEqual(AA_TEXT);
      });

      it('chip fills and progress track are translucent rgba tints', () => {
        for (const kind of CHIP_KINDS) {
          expect(css[`--card-status-${kind}-bg`]).toMatch(/^rgba\(/);
        }
        expect(css['--card-progress-track']).toMatch(/^rgba\(/);
      });

      it('action-bar active icon meets WCAG AA on the theme background', () => {
        expect(
          contrastRatio(css['--card-actionbar-icon-active'], resolved.colors.background)
        ).toBeGreaterThanOrEqual(AA_TEXT);
      });
    });
  });

  it('deriveCardExtensionTokens is pure: identical inputs produce identical outputs', () => {
    const resolved = resolveTheme({ tier: 'builtin', theme: builtInThemes.aurora }, 'dark', false);
    const a = deriveCardExtensionTokens(
      resolved.status,
      resolved.colors,
      resolved.card,
      resolved.colorMode
    );
    const b = deriveCardExtensionTokens(
      resolved.status,
      resolved.colors,
      resolved.card,
      resolved.colorMode
    );
    expect(a).toEqual(b);
  });

  it('tokenOverrides still win over derived card extension tokens', () => {
    // Overrides are baked into the ResolvedTheme via applyTokenOverrides
    // (resolveToCSS is a pure emission step and no longer takes overrides).
    const resolved = resolveTheme({ tier: 'builtin', theme: builtInThemes.aurora }, 'dark', false);
    const overridden = applyTokenOverrides(resolved, { '--card-progress-fill': '#ff0000' });
    const css = resolveToCSS(overridden);
    expect(css['--card-progress-fill']).toBe('#ff0000');
  });
});
