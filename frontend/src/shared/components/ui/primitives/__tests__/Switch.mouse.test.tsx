/**
 * Switch — exactly one onChange per click.
 *
 * Guards against re-adding the Checkbox mouse-activation forwarder here: React
 * Aria's own press path already toggles a Switch on mouse input, so a forwarder
 * makes every click fire onChange twice (seen live as duplicate PUTs).
 */

import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import { Switch } from '../Switch';

describe('Switch mouse activation', () => {
  it('calls onChange exactly once per click', async () => {
    const onChange = vi.fn();
    render(<Switch isSelected={false} onChange={onChange} aria-label="greet" />);
    await userEvent.click(screen.getByRole('switch'));
    await new Promise((r) => queueMicrotask(() => r(undefined)));
    expect(onChange).toHaveBeenCalledTimes(1);
    expect(onChange).toHaveBeenCalledWith(true);
  });

  it('does not fire when disabled', async () => {
    const onChange = vi.fn();
    render(<Switch isSelected={false} isDisabled onChange={onChange} aria-label="greet" />);
    await userEvent.click(screen.getByRole('switch'));
    await new Promise((r) => queueMicrotask(() => r(undefined)));
    expect(onChange).not.toHaveBeenCalled();
  });
});
