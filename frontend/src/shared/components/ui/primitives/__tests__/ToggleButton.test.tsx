/**
 * Unit tests for ToggleButton and ToggleButtonGroup RAC wrappers.
 *
 * Validates selected/unselected state classes, variant/size application,
 * focus-visible ring, disabled state, and ToggleButtonGroup layout.
 */

import { describe, it, expect, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { ToggleButton, ToggleButtonGroup } from '../ToggleButton';

describe('ToggleButton', () => {
  it('renders with default variant and size', () => {
    render(<ToggleButton>Toggle</ToggleButton>);
    const btn = screen.getByRole('button', { name: 'Toggle' });
    expect(btn).toBeDefined();
    expect(btn.className).toContain('px-4');
    expect(btn.className).toContain('py-2');
  });

  it('applies surface bg when not selected', () => {
    render(<ToggleButton>Off</ToggleButton>);
    const btn = screen.getByRole('button', { name: 'Off' });
    expect(btn.className).toContain('bg-[var(--surface-bg)]');
    expect(btn.className).toContain('text-[var(--color-text)]');
  });

  it('applies primary bg when selected', () => {
    render(<ToggleButton isSelected>On</ToggleButton>);
    const btn = screen.getByRole('button', { name: 'On' });
    expect(btn.className).toContain('bg-[var(--color-primary)]');
    expect(btn.className).toContain('text-text-on-primary');
  });

  it('applies sm size classes', () => {
    render(<ToggleButton size="sm">Small</ToggleButton>);
    const btn = screen.getByRole('button', { name: 'Small' });
    expect(btn.className).toContain('px-3');
    expect(btn.className).toContain('py-1.5');
  });

  it('applies lg size classes', () => {
    render(<ToggleButton size="lg">Large</ToggleButton>);
    const btn = screen.getByRole('button', { name: 'Large' });
    expect(btn.className).toContain('px-6');
    expect(btn.className).toContain('py-3');
    expect(btn.className).toContain('text-base');
  });

  it('includes focus-visible ring classes', () => {
    render(<ToggleButton>Focus</ToggleButton>);
    const btn = screen.getByRole('button', { name: 'Focus' });
    expect(btn.className).toContain('focus-visible:ring-2');
    expect(btn.className).toContain('focus-visible:outline-none');
  });

  it('includes disabled styling classes', () => {
    render(<ToggleButton>Disabled</ToggleButton>);
    const btn = screen.getByRole('button', { name: 'Disabled' });
    expect(btn.className).toContain('disabled:opacity-50');
    expect(btn.className).toContain('disabled:cursor-not-allowed');
  });

  it('fires onChange when toggled', async () => {
    const handler = vi.fn();
    const user = userEvent.setup();
    render(<ToggleButton onChange={handler}>Toggle</ToggleButton>);
    await user.click(screen.getByRole('button', { name: 'Toggle' }));
    expect(handler).toHaveBeenCalledOnce();
  });

  it('does not fire onChange when disabled', async () => {
    const handler = vi.fn();
    const user = userEvent.setup();
    render(
      <ToggleButton onChange={handler} isDisabled>
        Disabled
      </ToggleButton>
    );
    await user.click(screen.getByRole('button', { name: 'Disabled' }));
    expect(handler).not.toHaveBeenCalled();
  });

  it('merges additional className string', () => {
    render(<ToggleButton className="custom-toggle">Styled</ToggleButton>);
    const btn = screen.getByRole('button', { name: 'Styled' });
    expect(btn.className).toContain('custom-toggle');
  });
});

describe('ToggleButtonGroup', () => {
  it('renders children in a flex container', () => {
    render(
      <ToggleButtonGroup>
        <ToggleButton>A</ToggleButton>
        <ToggleButton>B</ToggleButton>
      </ToggleButtonGroup>
    );
    const buttons = screen.getAllByRole('button');
    expect(buttons).toHaveLength(2);
    const container = buttons[0].parentElement;
    expect(container?.className).toContain('flex');
    expect(container?.className).toContain('items-center');
    expect(container?.className).toContain('gap-2');
  });

  it('accepts custom className', () => {
    render(
      <ToggleButtonGroup className="my-group">
        <ToggleButton>A</ToggleButton>
      </ToggleButtonGroup>
    );
    const btn = screen.getByRole('button');
    expect(btn.parentElement?.className).toContain('my-group');
  });
});
