import { describe, it, expect } from 'vitest';
import {
  BURST_QUIET_MS,
  BURST_THRESHOLD,
  BURST_WINDOW_MS,
  createToastBurstGate,
} from '../toastBurstGate';

function setup() {
  let t = 1_000_000;
  const gate = createToastBurstGate(() => t);
  return { gate, advance: (ms: number) => (t += ms) };
}

describe('toastBurstGate', () => {
  it('shows individual toasts up to the threshold within the window', () => {
    const { gate } = setup();
    for (let i = 0; i < BURST_THRESHOLD; i++) {
      expect(gate.admit({ failed: false }).kind).toBe('individual');
    }
  });

  it('folds the next arrival in the window and later ones into the summary count', () => {
    const { gate, advance } = setup();
    for (let i = 0; i < BURST_THRESHOLD; i++) gate.admit({ failed: false });
    expect(gate.admit({ failed: false })).toEqual({ kind: 'summary', count: 1, failed: 0 });
    advance(100);
    expect(gate.admit({ failed: true })).toEqual({ kind: 'summary', count: 2, failed: 1 });
    expect(gate.inBurst()).toBe(true);
  });

  it('does not start a burst when arrivals are spread beyond the window', () => {
    const { gate, advance } = setup();
    for (let i = 0; i < 10; i++) {
      expect(gate.admit({ failed: false }).kind).toBe('individual');
      advance(BURST_WINDOW_MS / BURST_THRESHOLD + 1);
    }
  });

  it('keeps the burst going while arrivals continue, then ends it after the quiet period', () => {
    const { gate, advance } = setup();
    for (let i = 0; i < 500; i++) {
      gate.admit({ failed: false });
      advance(100);
    }
    expect(gate.inBurst()).toBe(true);
    // A late arrival just inside the quiet period keeps the burst alive.
    advance(BURST_QUIET_MS - 200);
    expect(gate.admit({ failed: false }).kind).toBe('summary');
    advance(BURST_QUIET_MS - 1);
    expect(gate.inBurst()).toBe(true);
    advance(1);
    expect(gate.inBurst()).toBe(false);
    expect(gate.admit({ failed: false }).kind).toBe('individual');
  });

  it('keeps the summary hidden after the user dismisses it, until the burst ends', () => {
    const { gate, advance } = setup();
    for (let i = 0; i <= BURST_THRESHOLD; i++) gate.admit({ failed: false });
    gate.summaryDismissed();
    expect(gate.admit({ failed: false }).kind).toBe('suppressed');
    advance(BURST_QUIET_MS);
    expect(gate.admit({ failed: false }).kind).toBe('individual');
  });

  it('ignores a dismissal outside a burst', () => {
    const { gate } = setup();
    gate.summaryDismissed();
    for (let i = 0; i < BURST_THRESHOLD; i++) gate.admit({ failed: false });
    expect(gate.admit({ failed: false }).kind).toBe('summary');
  });
});
