/**
 * Unit tests for Skeleton component.
 */

import { describe, it, expect } from 'vitest';
import { render } from '@testing-library/react';
import { Skeleton } from '../Skeleton';

describe('Skeleton', () => {
  it('renders with aria-hidden', () => {
    const { container } = render(<Skeleton />);
    const el = container.firstElementChild as HTMLElement;
    expect(el.getAttribute('aria-hidden')).toBe('true');
  });

  it('uses pulse animation', () => {
    const { container } = render(<Skeleton />);
    const el = container.firstElementChild as HTMLElement;
    expect(el.className).toContain('animate-pulse');
  });

  it('uses surface bg CSS variable', () => {
    const { container } = render(<Skeleton />);
    const el = container.firstElementChild as HTMLElement;
    expect(el.className).toContain('bg-[var(--surface-bg)]');
  });

  it('applies text variant by default (rounded-md)', () => {
    const { container } = render(<Skeleton />);
    const el = container.firstElementChild as HTMLElement;
    expect(el.className).toContain('rounded-md');
  });

  it('applies circular variant (rounded-full)', () => {
    const { container } = render(<Skeleton variant="circular" />);
    const el = container.firstElementChild as HTMLElement;
    expect(el.className).toContain('rounded-full');
  });

  it('applies rectangular variant (rounded-xl)', () => {
    const { container } = render(<Skeleton variant="rectangular" />);
    const el = container.firstElementChild as HTMLElement;
    expect(el.className).toContain('rounded-xl');
  });

  it('accepts custom width and height', () => {
    const { container } = render(<Skeleton width="200px" height="40px" />);
    const el = container.firstElementChild as HTMLElement;
    expect(el.style.width).toBe('200px');
    expect(el.style.height).toBe('40px');
  });

  it('merges custom className', () => {
    const { container } = render(<Skeleton className="my-skeleton" />);
    const el = container.firstElementChild as HTMLElement;
    expect(el.className).toContain('my-skeleton');
  });
});
