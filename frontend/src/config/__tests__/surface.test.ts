/**
 * Unit tests for surfaceClasses() utility.
 *
 * - Returns non-empty string for all valid variant/options combos
 * - Supports all 6 variants
 * - Hover option includes hover state classes
 * - No runtime glass/solid conditional logic (structural — verified by code review)
 * - All outputs include `border` and `transition-all`
 */

import { describe, it, expect } from 'vitest';
import { surfaceClasses, type SurfaceVariant } from '../surface';

const ALL_VARIANTS: SurfaceVariant[] = [
  'card',
  'raised',
  'panel',
  'modal',
  'overlay',
  'tooltip',
  'dropdown',
  'input',
];
const ALL_ROUNDED = ['sm', 'md', 'lg', 'xl', '2xl', 'full'] as const;

describe('surfaceClasses', () => {
  it('returns a non-empty string with no arguments', () => {
    const result = surfaceClasses();
    expect(result).toBeTruthy();
    expect(result.length).toBeGreaterThan(0);
  });

  describe('variant support', () => {
    it.each(ALL_VARIANTS)('returns non-empty string for variant "%s"', (variant) => {
      const result = surfaceClasses(variant);
      expect(result).toBeTruthy();
    });
  });

  describe('base classes', () => {
    it.each(ALL_VARIANTS)('includes "border" and a transition for variant "%s"', (variant) => {
      const result = surfaceClasses(variant);
      expect(result).toContain('border');
      expect(result).toMatch(/transition/);
    });

    it('includes border and transition-all with hover enabled', () => {
      const result = surfaceClasses('card', { hover: true });
      expect(result).toContain('border');
      expect(result).toContain('transition-all');
    });
  });

  describe('hover option', () => {
    it('includes hover classes when hover is true', () => {
      const result = surfaceClasses('card', { hover: true });
      expect(result).toContain('hover:');
      expect(result).toContain('hover:bg-[var(--surface-bg-hover)]');
      expect(result).toContain('hover:border-[var(--surface-border-hover)]');
      expect(result).toContain('hover:-translate-y-0.5');
    });

    it('does not include hover classes when hover is false', () => {
      const result = surfaceClasses('card', { hover: false });
      expect(result).not.toContain('hover:bg-[var(--surface-bg-hover)]');
      expect(result).not.toContain('hover:-translate-y-0.5');
    });

    it('does not include hover classes by default', () => {
      const result = surfaceClasses('card');
      expect(result).not.toContain('hover:bg-[var(--surface-bg-hover)]');
    });
  });

  describe('rounded option', () => {
    it('defaults to rounded-xl', () => {
      const result = surfaceClasses('card');
      expect(result).toContain('rounded-xl');
    });

    it.each(ALL_ROUNDED)('applies rounded-%s when specified', (size) => {
      const result = surfaceClasses('card', { rounded: size });
      expect(result).toContain(`rounded-${size}`);
    });
  });

  describe('variant-specific classes', () => {
    it('card variant includes shadow', () => {
      const result = surfaceClasses('card');
      expect(result).toContain(
        'shadow-[var(--surface-inner-shadow),var(--surface-bottom-shadow),0_4px_16px_var(--surface-shadow)]'
      );
    });

    it('card variant with hover includes hover shadow', () => {
      const result = surfaceClasses('card', { hover: true });
      expect(result).toContain(
        'hover:shadow-[var(--surface-inner-shadow),var(--surface-bottom-shadow),0_8px_24px_var(--surface-shadow)]'
      );
    });

    it('panel variant includes panel-specific bg and border', () => {
      const result = surfaceClasses('panel');
      expect(result).toContain('bg-[var(--panel-background,var(--surface-bg))]');
      expect(result).toContain('border-[var(--panel-border,var(--surface-border))]');
    });
    it('panel and modal variants do NOT also emit the base surface bg/border', () => {
      // Two same-property utilities resolve by stylesheet order, not class
      // order — the base bg-[var(--surface-bg)] sorts later and would win,
      // silently overriding the variant token (regression guard).
      for (const variant of ['panel', 'modal'] as const) {
        const result = surfaceClasses(variant);
        expect(result).not.toContain('bg-[var(--surface-bg)] ');
        expect(result.endsWith('bg-[var(--surface-bg)]')).toBe(false);
        expect(result).not.toContain('border-[var(--surface-border)] ');
      }
    });

    it('modal variant includes elevated tokens', () => {
      const result = surfaceClasses('modal');
      expect(result).toContain('surface-elevated-backdrop');
      expect(result).toContain('bg-[var(--surface-elevated-bg)]');
      expect(result).toContain('border-[var(--surface-elevated-border)]');
      expect(result).toContain(
        'shadow-[var(--surface-elevated-inner-shadow),var(--surface-bottom-shadow),0_8px_32px_var(--surface-elevated-shadow)]'
      );
    });

    it('tooltip variant includes compact padding', () => {
      const result = surfaceClasses('tooltip');
      expect(result).toContain('px-3');
      expect(result).toContain('py-2');
      expect(result).toContain('text-sm');
    });

    it('dropdown variant includes shadow', () => {
      const result = surfaceClasses('dropdown');
      expect(result).toContain(
        'shadow-[var(--surface-inner-shadow),var(--surface-bottom-shadow),0_8px_32px_var(--surface-shadow)]'
      );
    });

    it('input variant includes input-specific tokens and focus-within', () => {
      const result = surfaceClasses('input');
      expect(result).toContain('bg-[var(--input-bg,var(--surface-bg))]');
      expect(result).toContain('border-[var(--input-border,var(--surface-border))]');
      expect(result).toContain(
        'focus-within:border-[var(--input-border-focus,var(--color-primary))]'
      );
    });
  });

  describe('CSS variable driven', () => {
    it('uses surface-backdrop utility for backdrop filter', () => {
      const result = surfaceClasses('card');
      expect(result).toContain('surface-backdrop');
    });

    it('uses --surface-bg CSS variable for background', () => {
      const result = surfaceClasses('card');
      expect(result).toContain('bg-[var(--surface-bg)]');
    });

    it('uses --surface-border CSS variable for border color', () => {
      const result = surfaceClasses('card');
      expect(result).toContain('border-[var(--surface-border)]');
    });
  });

  describe('glassmorphism utilities in base classes', () => {
    // The flat tiers carry no backdrop filter or grain: `input` is a recessed
    // well, `raised` is an object resting on glass, and `overlay`/`tooltip` float
    // over arbitrary content — blurring what is behind those turns a node into a
    // grey wash that competes with the card's own text.
    const OPAQUE_VARIANTS: SurfaceVariant[] = ['input', 'raised', 'overlay', 'tooltip'];
    const GLASS_VARIANTS = ALL_VARIANTS.filter((v) => !OPAQUE_VARIANTS.includes(v));

    it.each(OPAQUE_VARIANTS)('omits the glass utilities for variant "%s"', (variant) => {
      const result = surfaceClasses(variant);
      expect(result).not.toContain('surface-backdrop');
      expect(result).not.toContain('surface-noise');
    });

    it.each(GLASS_VARIANTS)('includes surface-backdrop for variant "%s"', (variant) => {
      const result = surfaceClasses(variant);
      expect(result).toContain('surface-backdrop');
    });

    it.each(GLASS_VARIANTS)('includes surface-noise for variant "%s"', (variant) => {
      const result = surfaceClasses(variant);
      expect(result).toContain('surface-noise');
    });

    it('input variant is a solid well — no glass backdrop or noise', () => {
      const result = surfaceClasses('input');
      expect(result).not.toContain('surface-backdrop');
      expect(result).not.toContain('surface-noise');
      expect(result).toContain('shadow-[var(--input-inner-shadow)]');
    });

    it('raised variant is a solid elevated surface — no glass backdrop or noise', () => {
      const result = surfaceClasses('raised');
      expect(result).not.toContain('surface-backdrop');
      expect(result).not.toContain('surface-noise');
      expect(result).toContain('bg-[var(--surface-raised-bg,var(--surface-bg))]');
      expect(result).toContain('shadow-[var(--surface-raised-shadow)]');
    });

    it('raised variant lifts on hover', () => {
      const result = surfaceClasses('raised', { hover: true });
      expect(result).toContain('hover:-translate-y-0.5');
      expect(result).toContain(
        'hover:shadow-[var(--surface-raised-shadow-hover,var(--surface-raised-shadow))]'
      );
    });
  });

  describe('compound shadow format', () => {
    it('card hover shadow uses compound format with inner + bottom + outer', () => {
      const result = surfaceClasses('card', { hover: true });
      expect(result).toContain(
        'hover:shadow-[var(--surface-inner-shadow),var(--surface-bottom-shadow),0_8px_24px_var(--surface-shadow)]'
      );
    });
  });
});
