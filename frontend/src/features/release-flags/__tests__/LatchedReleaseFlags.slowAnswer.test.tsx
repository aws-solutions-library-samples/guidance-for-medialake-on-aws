/**
 * Real OpenFeature client, real gate, real latch, a provider whose first answer is late.
 * No saved copy: the page is blank for up to 3 seconds, then the app draws with the
 * catalog default (off), and the late answer (on) is not applied in this page load.
 */
import { act, render, screen } from '@testing-library/react';
import { OpenFeature } from '@openfeature/web-sdk';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const control = vi.hoisted(() => ({
  release: (() => undefined) as () => void,
  answer: true,
}));

vi.mock('../createProvider', () => ({
  createReleaseFlagsProvider: () => ({
    metadata: { name: 'late-provider' },
    runsOn: 'client' as const,
    initialize: () =>
      new Promise<void>((resolve) => {
        control.release = resolve;
      }),
    resolveBooleanEvaluation: () => ({ value: control.answer, reason: 'STATIC' }),
    resolveStringEvaluation: () => ({ value: '', reason: 'STATIC' }),
    resolveNumberEvaluation: () => ({ value: 0, reason: 'STATIC' }),
    resolveObjectEvaluation: () => ({ value: {}, reason: 'STATIC' }),
  }),
}));

import { ReleaseFlagsProvider } from '../ReleaseFlagsProvider';
import { RELEASE_FLAGS_GATE_TIMEOUT_MS } from '../ReleaseFlagsGate';
import { LatchedReleaseFlags, useLatchedReleaseFlag } from '../LatchedReleaseFlags';

function Probe() {
  return <p>{useLatchedReleaseFlag('spaces') ? 'spaces' : 'console'}</p>;
}

function renderApp() {
  return render(
    <ReleaseFlagsProvider>
      <LatchedReleaseFlags>
        <Probe />
      </LatchedReleaseFlags>
    </ReleaseFlagsProvider>
  );
}

beforeEach(() => {
  vi.useFakeTimers();
  control.answer = true;
});

afterEach(async () => {
  vi.useRealTimers();
  await OpenFeature.clearProviders();
});

describe('latch with a slow first flag answer', () => {
  it('is blank before 3 seconds, then the console, and stays the console after the late answer', async () => {
    renderApp();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(RELEASE_FLAGS_GATE_TIMEOUT_MS - 100);
    });
    expect(screen.queryByText('console')).not.toBeInTheDocument();
    expect(screen.queryByText('spaces')).not.toBeInTheDocument();

    await act(async () => {
      await vi.advanceTimersByTimeAsync(200);
    });
    expect(screen.getByText('console')).toBeInTheDocument();

    await act(async () => {
      control.release();
      await vi.advanceTimersByTimeAsync(50);
    });
    expect(screen.getByText('console')).toBeInTheDocument();
    expect(screen.queryByText('spaces')).not.toBeInTheDocument();
  });

  it('uses the answer when it comes inside 3 seconds', async () => {
    renderApp();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(500);
      control.release();
      await vi.advanceTimersByTimeAsync(50);
    });
    expect(screen.getByText('spaces')).toBeInTheDocument();
  });
});
