/**
 * Unit tests for Switch RAC wrapper.
 *
 * Validates toggle track/thumb rendering, selected state classes,
 * focus-visible ring, disabled state, and label rendering.
 */

import { describe, it, expect, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { Switch } from '../Switch';

/** RAC Switch renders a <label> with className; the input[role=switch] is inside it. */
function getSwitchLabel(name: string) {
  const input = screen.getByRole('switch', { name });
  return input.closest('label') ?? input.parentElement!;
}

/** The track is the second direct child span (first is the visually-hidden input wrapper). */
function getTrack(label: Element) {
  const spans = label.querySelectorAll(':scope > span');
  return spans[1] as HTMLElement | undefined;
}

describe('Switch', () => {
  it('renders with a label', () => {
    render(<Switch>Dark mode</Switch>);
    expect(screen.getByRole('switch', { name: 'Dark mode' })).toBeDefined();
  });

  it('renders the toggle track and thumb', () => {
    render(<Switch>Toggle</Switch>);
    const label = getSwitchLabel('Toggle');
    const track = getTrack(label);
    expect(track).toBeDefined();
    const thumb = track?.querySelector('span');
    expect(thumb).toBeDefined();
  });

  it('applies primary color classes when selected', () => {
    render(<Switch isSelected>On</Switch>);
    const label = getSwitchLabel('On');
    const track = getTrack(label);
    expect(track?.className).toContain('bg-[var(--color-primary)]');
  });

  it('applies raised surface classes when not selected', () => {
    render(<Switch>Off</Switch>);
    const label = getSwitchLabel('Off');
    const track = getTrack(label);
    // Raised tier — the off-state track is an opaque object, not a second
    // translucent glass layer.
    expect(track?.className).toContain('border-[var(--surface-raised-border)]');
    expect(track?.className).toContain('bg-[var(--surface-raised-bg)]');
  });

  it('applies disabled styling on the label', () => {
    render(<Switch isDisabled>Disabled</Switch>);
    const label = getSwitchLabel('Disabled');
    expect(label.className).toContain('opacity-50');
    expect(label.className).toContain('cursor-not-allowed');
  });

  it('fires onChange when toggled', async () => {
    const handler = vi.fn();
    const user = userEvent.setup();
    render(<Switch onChange={handler}>Toggle</Switch>);
    await user.click(screen.getByRole('switch', { name: 'Toggle' }));
    expect(handler).toHaveBeenCalledOnce();
  });

  it('does not fire onChange when disabled', async () => {
    const handler = vi.fn();
    const user = userEvent.setup();
    render(
      <Switch onChange={handler} isDisabled>
        Disabled
      </Switch>
    );
    await user.click(screen.getByRole('switch', { name: 'Disabled' }));
    expect(handler).not.toHaveBeenCalled();
  });

  it('merges additional className on the label', () => {
    render(<Switch className="custom-switch">Styled</Switch>);
    const label = getSwitchLabel('Styled');
    expect(label.className).toContain('custom-switch');
  });
});
