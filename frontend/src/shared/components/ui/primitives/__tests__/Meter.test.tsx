/**
 * Unit tests for Meter RAC wrapper.
 *
 * Validates rendering, label display, value display, track/fill styling,
 * and className merging.
 */

import { describe, it, expect } from 'vitest';
import { render, screen } from '@testing-library/react';
import { Meter } from '../Meter';

describe('Meter', () => {
  it('renders a meter element', () => {
    render(<Meter aria-label="Usage" value={50} />);
    expect(screen.getByRole('meter', { name: 'Usage' })).toBeDefined();
  });

  it('renders with a label', () => {
    render(<Meter label="Disk usage" value={75} />);
    expect(screen.getByText('Disk usage')).toBeDefined();
  });

  it('displays the percentage value when label is present', () => {
    render(<Meter label="Usage" value={75} />);
    expect(screen.getByText('75%')).toBeDefined();
  });

  it('renders the track with surface styling', () => {
    const { container } = render(<Meter aria-label="Usage" value={50} />);
    const track = container.querySelector('.rounded-full.overflow-hidden');
    expect(track).toBeDefined();
    expect(track?.className).toContain('bg-[var(--surface-bg)]');
    expect(track?.className).toContain('border-[var(--surface-border)]');
  });

  it('renders the fill bar with primary color', () => {
    const { container } = render(<Meter aria-label="Usage" value={60} />);
    const fills = container.querySelectorAll('.bg-\\[var\\(--color-primary\\)\\]');
    expect(fills.length).toBeGreaterThan(0);
  });

  it('sets fill width based on percentage', () => {
    const { container } = render(<Meter aria-label="Usage" value={40} />);
    const track = container.querySelector('.overflow-hidden');
    const fill = track?.querySelector('[style]') as HTMLElement | null;
    expect(fill?.style.width).toBe('40%');
  });

  it('merges additional className', () => {
    render(<Meter aria-label="Usage" value={50} className="custom-meter" />);
    const meter = screen.getByRole('meter', { name: 'Usage' });
    expect(meter.className).toContain('custom-meter');
  });
});
