/**
 * The wrapper registers the OFREP provider once when the signed-in shell mounts, shows
 * the app when the flags are ready, and stops the provider's polling on unmount so a
 * signed-out tab makes no more requests.
 */
import { act, render, screen } from '@testing-library/react';
import { OpenFeature, type Provider, type ResolutionDetails } from '@openfeature/web-sdk';
import { useBooleanFlagValue } from '@openfeature/react-sdk';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const fake = vi.hoisted(() => ({
  created: [] as unknown[],
  settle: undefined as undefined | ((outcome: 'ready' | 'fail') => void),
}));

vi.mock('../createProvider', () => ({
  createReleaseFlagsProvider: () => {
    const provider = {
      metadata: { name: 'fake-ofrep' },
      runsOn: 'client',
      onClose: vi.fn(async () => undefined),
      initialize: () =>
        new Promise<void>((resolve, reject) => {
          fake.settle = (outcome) => (outcome === 'ready' ? resolve() : reject(new Error('down')));
        }),
      resolveBooleanEvaluation: (key: string, def: boolean): ResolutionDetails<boolean> => ({
        value: key === 'shown' ? true : def,
      }),
      resolveStringEvaluation: (_k: string, d: string): ResolutionDetails<string> => ({ value: d }),
      resolveNumberEvaluation: (_k: string, d: number): ResolutionDetails<number> => ({ value: d }),
      resolveObjectEvaluation: <T,>(_k: string, d: T): ResolutionDetails<T> => ({ value: d }),
    } satisfies Provider;
    fake.created.push(provider);
    return provider;
  },
}));

// An empty catalog registers no provider (see ReleaseFlagsProvider.emptyCatalog.test.tsx).
// These tests are about a catalog with flags, whatever the real catalog holds.
vi.mock('../catalog', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../catalog')>()),
  hasReleaseFlags: () => true,
}));

import { ReleaseFlagsProvider } from '../ReleaseFlagsProvider';

function Probe() {
  const on = useBooleanFlagValue('shown', false);
  return <p>{on ? 'flag on' : 'flag off'}</p>;
}

beforeEach(() => {
  fake.created = [];
  fake.settle = undefined;
});

afterEach(async () => {
  await OpenFeature.clearProviders();
});

describe('ReleaseFlagsProvider', () => {
  it('holds the app back until the provider is ready, then shows it with the flag value', async () => {
    render(
      <ReleaseFlagsProvider>
        <Probe />
      </ReleaseFlagsProvider>
    );
    expect(screen.queryByText(/flag o/)).not.toBeInTheDocument();

    await act(async () => {
      fake.settle?.('ready');
    });
    expect(await screen.findByText('flag on')).toBeInTheDocument();
  });

  it('shows the app with catalog defaults when the provider fails', async () => {
    render(
      <ReleaseFlagsProvider>
        <p>the app</p>
      </ReleaseFlagsProvider>
    );

    await act(async () => {
      fake.settle?.('fail');
    });
    expect(await screen.findByText('the app')).toBeInTheDocument();
  });

  it('registers one provider and stops its polling on unmount', async () => {
    const view = render(
      <ReleaseFlagsProvider>
        <p>the app</p>
      </ReleaseFlagsProvider>
    );
    await act(async () => {
      fake.settle?.('ready');
    });
    expect(fake.created).toHaveLength(1);

    view.unmount();
    const provider = fake.created[0] as { onClose: ReturnType<typeof vi.fn> };
    expect(provider.onClose).toHaveBeenCalled();
  });
});
