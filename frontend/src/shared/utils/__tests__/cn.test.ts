import { describe, expect, it } from 'vitest';
import tailwindConfig from '../../../../tailwind.config';
import { cn } from '../cn';

/** Every custom font size the Tailwind config adds on top of the default scale. */
const customFontSizes = Object.keys(tailwindConfig.theme?.extend?.fontSize ?? {});

describe('cn', () => {
  it('still lets a later utility replace an earlier one for the same property', () => {
    expect(cn('px-3 py-1.5', 'p-0')).toBe('p-0');
    expect(cn('text-sm', 'text-base')).toBe('text-base');
    expect(cn('text-text', 'text-primary')).toBe('text-primary');
  });

  it('has custom font sizes to check', () => {
    expect(customFontSizes).toContain('micro-1');
  });

  it.each(customFontSizes)('keeps the custom font size text-%s beside a text colour', (size) => {
    // tailwind-merge reads an unknown `text-*` as a colour, so before the sizes
    // were registered the later colour removed the size in both orders.
    expect(cn(`text-${size} text-text`)).toBe(`text-${size} text-text`);
    expect(cn(`text-text text-${size}`)).toBe(`text-text text-${size}`);
  });

  it.each(customFontSizes)('treats text-%s as a font size that a later size replaces', (size) => {
    expect(cn(`text-${size}`, 'text-sm')).toBe('text-sm');
    expect(cn('text-sm', `text-${size}`)).toBe(`text-${size}`);
  });

  it('keeps the size on the metadata card pill, which sets its colour after it', () => {
    const merged = cn(
      'absolute -bottom-2.5 rounded-full border px-2 py-0.5 text-micro-1 font-extrabold',
      'text-text transition-colors hover:text-primary',
      'right-2.5'
    );
    expect(merged.split(' ')).toContain('text-micro-1');
    expect(merged.split(' ')).toContain('text-text');
  });
});
