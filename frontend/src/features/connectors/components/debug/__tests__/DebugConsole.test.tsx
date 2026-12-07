/**
 * The Debug Console shows only what applies: the object trace for a connector that
 * browses an object store, and the breaker badge once the worker recorded a breaker.
 */

import { cleanup, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

const mocks = vi.hoisted(() => ({ traced: [] as string[] }));

vi.mock('@/i18n', () => ({
  useI18n: () => ({ t: (key: string) => key }),
}));

vi.mock('../../../api', () => ({
  useConnectorHealth: () => ({
    data: { breaker: { state: 'closed', waiting: 0, replayAllowed: true, label: 'Closed' } },
  }),
  useObjectTrace: (_id: string, uri: string) => {
    mocks.traced.push(uri);
    return { data: undefined, isLoading: false, isError: false };
  },
}));
vi.mock('../LiveMetricsStrip', () => ({ LiveMetricsStrip: () => null }));
vi.mock('../InvocationStream', () => ({ InvocationStream: () => null }));

import { DebugConsole } from '../DebugConsole';

afterEach(() => {
  cleanup();
  mocks.traced = [];
});

describe('DebugConsole', () => {
  it('offers the trace and the breaker for a connector that has them', () => {
    render(<DebugConsole connectorId="c1" initialStorageUri="s3://b/k" canTrace hasBreaker />);

    expect(screen.getByTestId('debug-object-trace')).toBeInTheDocument();
    expect(screen.getByText('CONNECTORS.DEBUG.BREAKER.LABEL')).toBeInTheDocument();
    expect(mocks.traced).toContain('s3://b/k');
  });

  it('offers neither to a connector without browse or a recorded breaker', () => {
    render(
      <DebugConsole
        connectorId="c1"
        initialStorageUri="s3://b/k"
        canTrace={false}
        hasBreaker={false}
      />
    );

    expect(screen.queryByTestId('debug-object-trace')).toBeNull();
    expect(screen.queryByText('CONNECTORS.DEBUG.BREAKER.LABEL')).toBeNull();
    // No trace request is made for an object story the connector does not have.
    expect(mocks.traced.every((uri) => uri === '')).toBe(true);
  });
});
