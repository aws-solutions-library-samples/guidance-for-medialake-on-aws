/**
 * The gate shows the app once the flags are ready, have failed, or 3 seconds have passed,
 * whichever is first. A slow or failed flag load never blocks the app.
 */
import { act, render, screen } from '@testing-library/react';
import { ProviderStatus } from '@openfeature/web-sdk';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const status = vi.hoisted(() => ({ current: 'NOT_READY' as string }));

vi.mock('@openfeature/react-sdk', () => ({
  useOpenFeatureClientStatus: () => status.current,
}));

import { ReleaseFlagsGate, RELEASE_FLAGS_GATE_TIMEOUT_MS } from '../ReleaseFlagsGate';

function renderGate() {
  return render(
    <ReleaseFlagsGate>
      <p>the app</p>
    </ReleaseFlagsGate>
  );
}

beforeEach(() => {
  vi.useFakeTimers();
  status.current = ProviderStatus.NOT_READY;
});

afterEach(() => {
  vi.useRealTimers();
});

describe('ReleaseFlagsGate', () => {
  it('waits for 3 seconds at most', () => {
    expect(RELEASE_FLAGS_GATE_TIMEOUT_MS).toBe(3000);
  });

  it('does not show the app before the flags are ready', () => {
    renderGate();
    expect(screen.queryByText('the app')).not.toBeInTheDocument();
  });

  it('shows the app when the provider is ready', () => {
    status.current = ProviderStatus.READY;
    renderGate();
    expect(screen.getByText('the app')).toBeInTheDocument();
  });

  it('shows the app when the provider has errored', () => {
    status.current = ProviderStatus.ERROR;
    renderGate();
    expect(screen.getByText('the app')).toBeInTheDocument();
  });

  it('shows the app when the provider has failed for good', () => {
    status.current = ProviderStatus.FATAL;
    renderGate();
    expect(screen.getByText('the app')).toBeInTheDocument();
  });

  it('shows the app once the provider turns ready', () => {
    const view = renderGate();
    expect(screen.queryByText('the app')).not.toBeInTheDocument();

    status.current = ProviderStatus.READY;
    view.rerender(
      <ReleaseFlagsGate>
        <p>the app</p>
      </ReleaseFlagsGate>
    );
    expect(screen.getByText('the app')).toBeInTheDocument();
  });

  it('shows the app after 3 seconds if the provider is still not ready', () => {
    renderGate();

    act(() => {
      vi.advanceTimersByTime(RELEASE_FLAGS_GATE_TIMEOUT_MS - 1);
    });
    expect(screen.queryByText('the app')).not.toBeInTheDocument();

    act(() => {
      vi.advanceTimersByTime(1);
    });
    expect(screen.getByText('the app')).toBeInTheDocument();
  });

  it('keeps the app on screen when the provider goes back to reconciling after the timeout', () => {
    renderGate();
    act(() => {
      vi.advanceTimersByTime(RELEASE_FLAGS_GATE_TIMEOUT_MS);
    });
    status.current = ProviderStatus.NOT_READY;
    act(() => {
      vi.advanceTimersByTime(10);
    });
    expect(screen.getByText('the app')).toBeInTheDocument();
  });
});
