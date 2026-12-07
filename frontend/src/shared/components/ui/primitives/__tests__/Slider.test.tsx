/**
 * Unit tests for Slider RAC wrapper.
 *
 * Validates label rendering, thumb presence, theme class application,
 * SliderOutput display, and disabled state.
 */

import { describe, it, expect } from 'vitest';
import { render, screen } from '@testing-library/react';
import { Slider } from '../Slider';

describe('Slider', () => {
  it('renders slider with label', () => {
    render(<Slider label="Volume" defaultValue={50} />);
    expect(screen.getByText('Volume')).toBeDefined();
    expect(screen.getByRole('slider')).toBeDefined();
  });

  it('renders the thumb element', () => {
    render(<Slider label="Brightness" defaultValue={30} />);
    const thumb = screen.getByRole('slider');
    expect(thumb).toBeDefined();
  });

  it('applies theme classes to the track', () => {
    const { container } = render(<Slider label="Opacity" defaultValue={50} />);
    // The track bar should use surface border token
    const trackBar = container.querySelector('.border-\\[var\\(--surface-border\\)\\]');
    expect(trackBar).not.toBeNull();
  });

  it('applies primary color to the thumb', () => {
    const { container } = render(<Slider label="Size" defaultValue={50} />);
    // The thumb is a div inside the track with primary color
    const thumbs = container.querySelectorAll('.bg-\\[var\\(--color-primary\\)\\]');
    // At least one element (thumb or fill) has primary color
    expect(thumbs.length).toBeGreaterThan(0);
  });

  it('applies primary color to the filled track portion', () => {
    const { container } = render(<Slider label="Progress" defaultValue={50} />);
    const fill = container.querySelector('.bg-\\[var\\(--color-primary\\)\\]');
    expect(fill).not.toBeNull();
  });

  it('renders SliderOutput when label is provided', () => {
    render(<Slider label="Volume" defaultValue={75} />);
    // RAC SliderOutput renders the current value as text
    expect(screen.getByText('75')).toBeDefined();
  });

  it('renders without label', () => {
    render(<Slider defaultValue={40} />);
    expect(screen.getByRole('slider')).toBeDefined();
  });

  it('applies disabled styling', () => {
    render(<Slider label="Disabled" defaultValue={50} isDisabled />);
    const group = screen.getByRole('group');
    expect(group.className).toContain('opacity-50');
  });

  it('merges additional className', () => {
    render(<Slider label="Custom" defaultValue={50} className="my-slider" />);
    const group = screen.getByRole('group');
    expect(group.className).toContain('my-slider');
  });
});
