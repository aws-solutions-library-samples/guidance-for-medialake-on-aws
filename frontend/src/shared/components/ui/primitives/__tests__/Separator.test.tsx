/**
 * Unit tests for Separator component.
 */

import { describe, it, expect } from 'vitest';
import { render, screen } from '@testing-library/react';
import { Separator } from '../Separator';

describe('Separator', () => {
  it('renders as an <hr> element', () => {
    render(<Separator />);
    const el = screen.getByRole('separator');
    expect(el.tagName).toBe('HR');
  });

  it('has horizontal orientation by default', () => {
    render(<Separator />);
    const el = screen.getByRole('separator');
    expect(el.getAttribute('aria-orientation')).toBe('horizontal');
  });

  it('applies horizontal classes by default', () => {
    render(<Separator />);
    const el = screen.getByRole('separator');
    expect(el.className).toContain('border-t');
    expect(el.className).toContain('w-full');
  });

  it('applies vertical orientation classes', () => {
    render(<Separator orientation="vertical" />);
    const el = screen.getByRole('separator');
    expect(el.getAttribute('aria-orientation')).toBe('vertical');
    expect(el.className).toContain('border-l');
    expect(el.className).toContain('h-full');
  });

  it('uses surface border CSS variable', () => {
    render(<Separator />);
    const el = screen.getByRole('separator');
    expect(el.className).toContain('border-[var(--surface-border)]');
  });

  it('merges custom className', () => {
    render(<Separator className="my-sep" />);
    expect(screen.getByRole('separator').className).toContain('my-sep');
  });
});
