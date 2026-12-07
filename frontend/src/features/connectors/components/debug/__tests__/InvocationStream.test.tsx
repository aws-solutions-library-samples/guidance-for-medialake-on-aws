/**
 * The invocation filters offer the values the connector's own worker reports, decided by
 * its capabilities, never by its type.
 */

import { cleanup, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';

vi.mock('@/i18n', () => ({
  useI18n: () => ({ t: (key: string) => key }),
}));

vi.mock('../../../api', () => ({
  useInvocations: () => ({ data: undefined, isLoading: false }),
}));

import { InvocationStream } from '../InvocationStream';
import type { Capability } from '../../../types';

afterEach(cleanup);

async function optionsOf(name: string): Promise<string[]> {
  const user = userEvent.setup();
  await user.click(screen.getByRole('button', { name: new RegExp(name) }));
  const options = screen.getAllByRole('option').map((o) => o.textContent ?? '');
  await user.keyboard('{Escape}');
  return options;
}

const TAMS: Capability[] = ['poll', 'sources', 'read_range', 'create_derived_asset_sources'];
const S3: Capability[] = ['browse', 'sync', 'upload'];

describe('InvocationStream filters', () => {
  it('offers a live-source connector its own outcomes and origins', async () => {
    render(<InvocationStream connectorId="c1" capabilities={TAMS} />);

    const outcomes = await optionsOf('CONNECTORS.DEBUG.INVOCATIONS.OUTCOME');
    expect(outcomes).toContain('CONNECTORS.DEBUG.OUTCOME.OBSERVED');
    expect(outcomes).toContain('CONNECTORS.DEBUG.OUTCOME.CUT_ATTACHED');
    expect(outcomes).not.toContain('CONNECTORS.DEBUG.OUTCOME.INGESTED');

    const origins = await optionsOf('CONNECTORS.DEBUG.INVOCATIONS.ORIGIN');
    expect(origins).toContain('CONNECTORS.DEBUG.ORIGIN.TICK');
    expect(origins).not.toContain('CONNECTORS.DEBUG.ORIGIN.REALTIME');

    expect(
      screen.getByPlaceholderText('CONNECTORS.DEBUG.INVOCATIONS.SEARCH_SOURCE')
    ).toBeInTheDocument();
  });

  it('keeps the object-store values for an object-store connector', async () => {
    render(<InvocationStream connectorId="c1" capabilities={S3} />);

    const outcomes = await optionsOf('CONNECTORS.DEBUG.INVOCATIONS.OUTCOME');
    expect(outcomes).toEqual([
      'CONNECTORS.DEBUG.INVOCATIONS.ALL_OUTCOMES',
      'CONNECTORS.DEBUG.OUTCOME.INGESTED',
      'CONNECTORS.DEBUG.OUTCOME.SKIPPED',
      'CONNECTORS.DEBUG.OUTCOME.FAILED',
    ]);

    const origins = await optionsOf('CONNECTORS.DEBUG.INVOCATIONS.ORIGIN');
    expect(origins).toEqual([
      'CONNECTORS.DEBUG.INVOCATIONS.ALL_ORIGINS',
      'CONNECTORS.DEBUG.ORIGIN.REALTIME',
      'CONNECTORS.DEBUG.ORIGIN.SYNC',
    ]);

    expect(screen.getByPlaceholderText('CONNECTORS.DEBUG.INVOCATIONS.SEARCH')).toBeInTheDocument();
  });
});
