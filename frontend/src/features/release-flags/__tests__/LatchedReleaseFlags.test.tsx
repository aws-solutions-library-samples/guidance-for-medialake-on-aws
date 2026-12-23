/**
 * The latch reads the `spaces` flag once and keeps it until it unmounts.
 * `useReleaseFlag` is mocked with a value the test changes, as a poll would.
 */
import { act, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

let live = false;
vi.mock('../useReleaseFlag', () => ({ useReleaseFlag: () => live }));

import { LatchedReleaseFlags, useLatchedReleaseFlag } from '../LatchedReleaseFlags';

function Probe() {
  return <p>{useLatchedReleaseFlag('spaces') ? 'on' : 'off'}</p>;
}

afterEach(() => {
  live = false;
});

describe('LatchedReleaseFlags', () => {
  it('keeps true after the live value turns false', () => {
    live = true;
    const { rerender } = render(
      <LatchedReleaseFlags>
        <Probe />
      </LatchedReleaseFlags>
    );
    expect(screen.getByText('on')).toBeInTheDocument();
    live = false;
    act(() => {
      rerender(
        <LatchedReleaseFlags>
          <Probe />
        </LatchedReleaseFlags>
      );
    });
    expect(screen.getByText('on')).toBeInTheDocument();
  });

  it('keeps false after the live value turns true', () => {
    const { rerender } = render(
      <LatchedReleaseFlags>
        <Probe />
      </LatchedReleaseFlags>
    );
    expect(screen.getByText('off')).toBeInTheDocument();
    live = true;
    act(() => {
      rerender(
        <LatchedReleaseFlags>
          <Probe />
        </LatchedReleaseFlags>
      );
    });
    expect(screen.getByText('off')).toBeInTheDocument();
  });

  it('reads again after an unmount and a new mount', () => {
    const first = render(
      <LatchedReleaseFlags>
        <Probe />
      </LatchedReleaseFlags>
    );
    expect(screen.getByText('off')).toBeInTheDocument();
    first.unmount();
    live = true;
    render(
      <LatchedReleaseFlags>
        <Probe />
      </LatchedReleaseFlags>
    );
    expect(screen.getByText('on')).toBeInTheDocument();
  });

  it('throws outside the provider instead of reading as off', () => {
    const error = vi.spyOn(console, 'error').mockImplementation(() => undefined);
    expect(() => render(<Probe />)).toThrow(/LatchedReleaseFlags/);
    error.mockRestore();
  });
});
