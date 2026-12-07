/**
 * Unit tests for ProgressBar RAC wrapper.
 *
 * Validates rendering, label display, determinate/indeterminate modes,
 * track/fill styling, and className merging.
 */

import { describe, it, expect } from 'vitest';
import { render, screen } from '@testing-library/react';
import { ProgressBar } from '../ProgressBar';

describe('ProgressBar', () => {
  it('renders a progressbar element', () => {
    render(<ProgressBar aria-label="Loading" value={50} />);
    expect(screen.getByRole('progressbar', { name: 'Loading' })).toBeDefined();
  });

  it('renders with a label', () => {
    render(<ProgressBar label="Uploading" value={30} />);
    expect(screen.getByText('Uploading')).toBeDefined();
  });

  it('displays the percentage value when label is present', () => {
    render(<ProgressBar label="Progress" value={65} />);
    expect(screen.getByText('65%')).toBeDefined();
  });

  it('renders the track with surface styling', () => {
    const { container } = render(<ProgressBar aria-label="Loading" value={50} />);
    const track = container.querySelector('.rounded-full.overflow-hidden');
    expect(track).toBeDefined();
    expect(track?.className).toContain('bg-[var(--surface-bg)]');
    expect(track?.className).toContain('border-[var(--surface-border)]');
  });

  it('renders the fill bar with primary color', () => {
    const { container } = render(<ProgressBar aria-label="Loading" value={50} />);
    const fills = container.querySelectorAll('.bg-\\[var\\(--color-primary\\)\\]');
    expect(fills.length).toBeGreaterThan(0);
  });

  it('sets fill width based on percentage', () => {
    const { container } = render(<ProgressBar aria-label="Loading" value={40} />);
    const track = container.querySelector('.overflow-hidden');
    const fill = track?.querySelector('[style]') as HTMLElement | null;
    expect(fill?.style.width).toBe('40%');
  });

  it('renders indeterminate mode without percentage text', () => {
    render(<ProgressBar label="Loading" isIndeterminate />);
    expect(screen.getByText('Loading')).toBeDefined();
    expect(screen.queryByText('%')).toBeNull();
  });

  it('renders indeterminate fill with animation class', () => {
    const { container } = render(<ProgressBar aria-label="Loading" isIndeterminate />);
    const track = container.querySelector('.overflow-hidden');
    const animatedFill = track?.querySelector(
      '.animate-\\[progress-indeterminate_1\\.5s_ease-in-out_infinite\\]'
    );
    expect(animatedFill).toBeDefined();
  });

  it('merges additional className', () => {
    render(<ProgressBar aria-label="Loading" value={50} className="custom-progress" />);
    const bar = screen.getByRole('progressbar', { name: 'Loading' });
    expect(bar.className).toContain('custom-progress');
  });
});
