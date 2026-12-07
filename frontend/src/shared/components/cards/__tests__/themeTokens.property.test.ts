/**
 * Property Test — Theme token completeness
 *
 * Theme token completeness
 *
 * For any theme in (aurora, neon, minimal, waves, silk, clouds) and
 * for any color mode in (light, dark), all 16 new tokens (6 card + 10 entity)
 * shall be defined with non-empty values.
 */

import { describe, it, expect } from 'vitest';
import * as fc from 'fast-check';
import { themes } from '@/config/themes';

// Token definitions

/** The 6 new card tokens */
const CARD_TOKENS = [
  'mediaBackground',
  'mediaPlaceholder',
  'mediaIcon',
  'badgeBackground',
  'badgeText',
  'selectedRing',
] as const;

/** The 10 entity gradient tokens */
const ENTITY_TOKENS = [
  'personGradientFrom',
  'personGradientTo',
  'orgGradientFrom',
  'orgGradientTo',
  'locationGradientFrom',
  'locationGradientTo',
  'interviewGradientFrom',
  'interviewGradientTo',
  'defaultGradientFrom',
  'defaultGradientTo',
] as const;

const ALL_THEMES = [
  'classic',
  'slate',
  'aurora',
  'frost',
  'obsidian',
  'neon',
  'waves',
  'silk',
  'brutalist',
] as const;
const ALL_MODES = ['light', 'dark'] as const;

// Generators

const themeArb = fc.constantFrom(...ALL_THEMES);
const modeArb = fc.constantFrom(...ALL_MODES);

// Theme token completeness

describe('Theme token completeness', () => {
  /**
   * For any theme × color mode combination, all 6 card tokens must be
   * defined with non-empty string values.
   */
  it('all 6 card tokens are defined with non-empty values for every theme × mode', () => {
    fc.assert(
      fc.property(themeArb, modeArb, (themeName, mode) => {
        const theme = themes[themeName];
        expect(theme).toBeDefined();
        expect(theme.card).toBeDefined();

        const cardTokens = theme.card[mode];
        expect(cardTokens).toBeDefined();

        for (const token of CARD_TOKENS) {
          const value = cardTokens[token as keyof typeof cardTokens];
          expect(value, `${themeName}.card.${mode}.${token} should be defined`).toBeDefined();
          expect(
            typeof value === 'string' && value.trim().length > 0,
            `${themeName}.card.${mode}.${token} should be a non-empty string, got: "${value}"`
          ).toBe(true);
        }
      }),
      { numRuns: 100 }
    );
  });

  /**
   * For any theme × color mode combination, all 10 entity gradient tokens
   * must be defined with non-empty string values.
   */
  it('all 10 entity tokens are defined with non-empty values for every theme × mode', () => {
    fc.assert(
      fc.property(themeArb, modeArb, (themeName, mode) => {
        const theme = themes[themeName];
        expect(theme).toBeDefined();
        expect(theme.entity).toBeDefined();

        const entityTokens = theme.entity[mode];
        expect(entityTokens).toBeDefined();

        for (const token of ENTITY_TOKENS) {
          const value = entityTokens[token as keyof typeof entityTokens];
          expect(value, `${themeName}.entity.${mode}.${token} should be defined`).toBeDefined();
          expect(
            typeof value === 'string' && value.trim().length > 0,
            `${themeName}.entity.${mode}.${token} should be a non-empty string, got: "${value}"`
          ).toBe(true);
        }
      }),
      { numRuns: 100 }
    );
  });

  /**
   * Sanity check: all 16 tokens are present across all curated themes × 2 modes.
   */
  it('covers all curated theme × mode combinations with 16 tokens each', () => {
    let totalTokensChecked = 0;

    for (const themeName of ALL_THEMES) {
      for (const mode of ALL_MODES) {
        const theme = themes[themeName];
        const cardTokens = theme.card[mode];
        const entityTokens = theme.entity[mode];

        for (const token of CARD_TOKENS) {
          expect(cardTokens[token as keyof typeof cardTokens]).toBeDefined();
          totalTokensChecked++;
        }

        for (const token of ENTITY_TOKENS) {
          expect(entityTokens[token as keyof typeof entityTokens]).toBeDefined();
          totalTokensChecked++;
        }
      }
    }

    // 8 curated themes × 2 modes × 16 tokens = 256
    expect(totalTokensChecked).toBe(ALL_THEMES.length * ALL_MODES.length * 16);
  });
});
