/**
 * MetadataField — the copy affordance's revert timer.
 *
 * The tick that says "Copied!" reverts after two seconds, and the timer used to be
 * fired and forgotten. Copy, then navigate away inside the window, and it fired into
 * an unmounted tree. React 19 dropped the "update on an unmounted component" warning,
 * so nothing said so — a silent no-op, which is why it needed a test rather than
 * waiting to be noticed.
 *
 * Both halves are asserted, because they are different bugs:
 *
 * - cleared on UNMOUNT — the leak itself;
 * - re-armed on a SECOND copy — without it the first timer survives and clears the
 *   tick early, so the affordance flickers off while the user is still looking at it.
 */

import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, screen, act } from '@testing-library/react';
import { MetadataField } from '../components/panels/MetadataField';

const writeText = vi.fn(() => Promise.resolve());

beforeEach(() => {
  vi.useFakeTimers();
  writeText.mockClear();
  Object.defineProperty(navigator, 'clipboard', {
    value: { writeText },
    configurable: true,
  });
});

afterEach(() => {
  vi.useRealTimers();
});

/** Click through act(), since the handler is async and sets state on resolve. */
async function clickCopy(label: string) {
  const button = screen.getByRole('button', { name: `Copy ${label}` });
  await act(async () => {
    button.click();
  });
}

describe('MetadataField copy timer', () => {
  it('shows the copied state, then reverts after the window', async () => {
    render(<MetadataField label="Asset ID" value="ast-1" copyable />);

    await clickCopy('Asset ID');
    expect(screen.getByRole('button', { name: 'Copied!' })).toBeInTheDocument();

    act(() => {
      vi.advanceTimersByTime(2000);
    });
    expect(screen.getByRole('button', { name: 'Copy Asset ID' })).toBeInTheDocument();
  });

  it('clears the revert timer on unmount', async () => {
    const clearSpy = vi.spyOn(globalThis, 'clearTimeout');
    const { unmount } = render(<MetadataField label="Asset ID" value="ast-1" copyable />);

    await clickCopy('Asset ID');
    const clearedBefore = clearSpy.mock.calls.length;
    unmount();

    // The timer is cancelled rather than left to fire into a tree that is gone.
    expect(clearSpy.mock.calls.length).toBeGreaterThan(clearedBefore);
    // And advancing past the window after unmount does not throw or warn.
    act(() => {
      vi.advanceTimersByTime(5000);
    });
    clearSpy.mockRestore();
  });

  it('re-arms the timer on a second copy rather than letting the first one win', async () => {
    render(<MetadataField label="Asset ID" value="ast-1" copyable />);

    await clickCopy('Asset ID');
    // 1.5s into the first window, copy again. The button's accessible name is
    // "Copied!" by now — that IS the state under test, so it is the handle used.
    act(() => {
      vi.advanceTimersByTime(1500);
    });
    await act(async () => {
      screen.getByRole('button', { name: 'Copied!' }).click();
    });

    // At the ORIGINAL deadline the tick must still be showing: the second copy owns
    // the window now. Without re-arming, the stale timer would clear it here — the
    // affordance flickering off half a second after the user pressed it.
    act(() => {
      vi.advanceTimersByTime(500);
    });
    expect(screen.getByRole('button', { name: 'Copied!' })).toBeInTheDocument();

    // And it does revert, on the new deadline.
    act(() => {
      vi.advanceTimersByTime(1500);
    });
    expect(screen.getByRole('button', { name: 'Copy Asset ID' })).toBeInTheDocument();
  });
});
