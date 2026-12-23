/**
 * With no flag in the catalog there is nothing to ask the Config service for.
 *
 * The provider polls once a minute from every open tab, and each poll runs the authorizer
 * and the Config service. With an empty catalog that is a request with no possible use, so
 * the wrapper registers no provider at all: the app shows at once and makes no flag request.
 * OpenFeature's own no-op provider then answers every read with the default it is given.
 */
import { render, screen } from '@testing-library/react';
import { OpenFeature } from '@openfeature/web-sdk';
import { useBooleanFlagValue } from '@openfeature/react-sdk';
import { afterEach, describe, expect, it, vi } from 'vitest';

const created = vi.hoisted(() => ({ count: 0 }));

vi.mock('../createProvider', () => ({
  createReleaseFlagsProvider: () => {
    created.count += 1;
    throw new Error('no provider may be built for an empty catalog');
  },
}));
vi.mock('../catalog', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../catalog')>()),
  hasReleaseFlags: () => false,
}));

import { ReleaseFlagsProvider } from '../ReleaseFlagsProvider';

function Probe() {
  const on = useBooleanFlagValue('anything', true);
  return <p>{on ? 'default on' : 'default off'}</p>;
}

afterEach(async () => {
  created.count = 0;
  await OpenFeature.clearProviders();
});

describe('ReleaseFlagsProvider with an empty catalog', () => {
  it('shows the app at once, with no wait for a provider', () => {
    render(
      <ReleaseFlagsProvider>
        <p>the app</p>
      </ReleaseFlagsProvider>
    );
    expect(screen.getByText('the app')).toBeInTheDocument();
  });

  it('builds no provider, so no flag request is ever made', () => {
    const setProvider = vi.spyOn(OpenFeature, 'setProvider');
    render(
      <ReleaseFlagsProvider>
        <p>the app</p>
      </ReleaseFlagsProvider>
    );
    expect(created.count).toBe(0);
    expect(setProvider).not.toHaveBeenCalled();
    setProvider.mockRestore();
  });

  it('still lets a flag hook run, answering the default it is given', () => {
    render(
      <ReleaseFlagsProvider>
        <Probe />
      </ReleaseFlagsProvider>
    );
    expect(screen.getByText('default on')).toBeInTheDocument();
  });
});
