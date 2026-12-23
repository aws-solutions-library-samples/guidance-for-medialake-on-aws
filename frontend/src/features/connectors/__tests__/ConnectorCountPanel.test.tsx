/**
 * The count panel of an active connector with a landing bucket and no first copy: the
 * newest count's objects and size, the billing line, a count to start when none has run,
 * and Start copy behind a confirmation that repeats the object count and size.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import type { ReactNode } from 'react';
import type { Connector, SyncHistoryEntry } from '../types';

const mocks = vi.hoisted(() => ({
  history: { data: [] as unknown, isLoading: false },
  mutate: vi.fn(),
  pending: false,
  toastSuccess: vi.fn(),
  toastError: vi.fn(),
}));

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, values?: Record<string, unknown>) =>
      values
        ? `${key}|${Object.entries(values)
            .map(([k, v]) => `${k}=${v}`)
            .join('|')}`
        : key,
  }),
}));
vi.mock('@/authorization', () => ({
  PermissionGate: ({ children }: { children: ReactNode }) => <>{children}</>,
}));
vi.mock('@/shared/components/ui/primitives', async (importOriginal) => {
  const actual = await importOriginal<Record<string, unknown>>();
  return { ...actual, toast: { success: mocks.toastSuccess, error: mocks.toastError } };
});
vi.mock('../api', () => ({
  useSyncHistory: () => mocks.history,
  useTriggerSync: () => ({ mutate: mocks.mutate, isPending: mocks.pending }),
}));

import { ConnectorCountPanel } from '../components/ConnectorCountPanel';

const connector = (over: Partial<Connector> = {}): Connector =>
  ({
    connectorId: 'c-1',
    status: 'active',
    landingBucket: { name: 'landing' },
    firstCopyStartedAt: null,
    ...over,
  }) as Connector;

const countEntry = (over: Partial<SyncHistoryEntry> = {}): SyncHistoryEntry => ({
  syncId: 'count-1',
  type: 'manual',
  status: 'completed',
  startedAt: '2026-12-19T10:00:00Z',
  stats: { totalObjectsScanned: 12345, totalBytesScanned: 5 * 1024 * 1024 * 1024 },
  triggeredBy: 'u',
  mode: 'count',
  ...over,
});

beforeEach(() => {
  mocks.history = { data: [], isLoading: false };
  mocks.pending = false;
  mocks.mutate.mockReset();
  mocks.toastSuccess.mockReset();
  mocks.toastError.mockReset();
});

afterEach(cleanup);

describe('with a finished count', () => {
  beforeEach(() => {
    mocks.history = { data: [countEntry()], isLoading: false };
  });

  it('shows the objects and total size of the newest count', () => {
    render(<ConnectorCountPanel connector={connector()} />);
    expect(screen.getByTestId('count-objects')).toHaveTextContent('12,345');
    expect(screen.getByTestId('count-size')).toHaveTextContent('5 GB');
  });

  it('says that the cloud provider bills for data leaving it', () => {
    render(<ConnectorCountPanel connector={connector()} />);
    expect(screen.getByTestId('count-billing')).toHaveTextContent('CONNECTORS.COUNT.BILLING');
  });

  it('asks for a confirmation that repeats the count and size before it copies', () => {
    render(<ConnectorCountPanel connector={connector()} />);

    fireEvent.click(screen.getByTestId('start-copy'));
    // Nothing is sent until the person confirms.
    expect(mocks.mutate).not.toHaveBeenCalled();
    const body = screen.getByTestId('start-copy-confirm-body');
    expect(body).toHaveTextContent('objects=12,345');
    expect(body).toHaveTextContent('size=5 GB');
  });

  it('starts a copy only after the confirmation', () => {
    render(<ConnectorCountPanel connector={connector()} onSyncStarted={vi.fn()} />);
    fireEvent.click(screen.getByTestId('start-copy'));
    fireEvent.click(screen.getByTestId('start-copy-confirm'));

    expect(mocks.mutate).toHaveBeenCalledTimes(1);
    expect(mocks.mutate.mock.calls[0][0]).toEqual({ connectorId: 'c-1', mode: 'copy' });
  });

  it('cancelling the confirmation starts nothing', () => {
    render(<ConnectorCountPanel connector={connector()} />);
    fireEvent.click(screen.getByTestId('start-copy'));
    const dialog = screen.getByRole('dialog');
    fireEvent.click(within(dialog).getByText('common:ACTIONS.CANCEL'));
    expect(mocks.mutate).not.toHaveBeenCalled();
  });

  it('reports the started sync and shows a toast', () => {
    const onSyncStarted = vi.fn();
    mocks.mutate.mockImplementation((_v, opts: { onSuccess: (d: unknown) => void }) =>
      opts.onSuccess({ syncId: 'copy-1', mode: 'copy' })
    );
    render(<ConnectorCountPanel connector={connector()} onSyncStarted={onSyncStarted} />);
    fireEvent.click(screen.getByTestId('start-copy'));
    fireEvent.click(screen.getByTestId('start-copy-confirm'));
    expect(onSyncStarted).toHaveBeenCalledWith('copy-1');
    expect(mocks.toastSuccess).toHaveBeenCalledWith('CONNECTORS.COUNT.COPY_STARTED');
  });

  it('shows the refusal when the copy is refused', () => {
    mocks.mutate.mockImplementation((_v, opts: { onError: (e: unknown) => void }) =>
      opts.onError({ code: 'CONNECTOR_PROVISIONING', status: 409 })
    );
    render(<ConnectorCountPanel connector={connector()} />);
    fireEvent.click(screen.getByTestId('start-copy'));
    fireEvent.click(screen.getByTestId('start-copy-confirm'));
    expect(mocks.toastError).toHaveBeenCalledWith('CONNECTORS.PROVISIONING.REFUSED');
  });

  it('shows a finished count without asking for one, and the button reads Count again', () => {
    render(<ConnectorCountPanel connector={connector()} />);
    expect(screen.queryByTestId('count-none-yet')).toBeNull();
    expect(screen.queryByTestId('count-running')).toBeNull();
    expect(screen.getByTestId('count-start')).toHaveTextContent('CONNECTORS.COUNT.RECOUNT');
    expect(screen.getByTestId('count-start')).not.toHaveTextContent('CONNECTORS.COUNT.START_COUNT');
  });

  it('a recount sends mode count', () => {
    render(<ConnectorCountPanel connector={connector()} />);
    fireEvent.click(screen.getByTestId('count-start'));
    expect(mocks.mutate.mock.calls[0][0]).toEqual({ connectorId: 'c-1', mode: 'count' });
  });

  it('does not offer Start copy while a sync holds the lock', () => {
    render(<ConnectorCountPanel connector={connector({ status: 'syncing' })} />);
    expect(screen.getByTestId('start-copy')).toBeDisabled();
    expect(screen.getByTestId('count-start')).toBeDisabled();
  });
});

describe('without a usable count', () => {
  it('offers a count when none has run, and keeps Start copy off', () => {
    render(<ConnectorCountPanel connector={connector()} />);
    expect(screen.getByTestId('count-none-yet')).toBeInTheDocument();
    expect(screen.getByTestId('count-start')).toHaveTextContent('CONNECTORS.COUNT.START_COUNT');
    expect(screen.getByTestId('start-copy')).toBeDisabled();
    expect(screen.getByTestId('start-copy-needs-count')).toBeInTheDocument();

    fireEvent.click(screen.getByTestId('count-start'));
    expect(mocks.mutate.mock.calls[0][0]).toEqual({ connectorId: 'c-1', mode: 'count' });
  });

  it('a running count shows counting and no totals', () => {
    mocks.history = { data: [countEntry({ status: 'running', stats: {} })], isLoading: false };
    render(<ConnectorCountPanel connector={connector()} />);
    expect(screen.getByTestId('count-running')).toBeInTheDocument();
    // A count that the platform started is shown; the panel does not ask for another.
    expect(screen.queryByTestId('count-none-yet')).toBeNull();
    expect(screen.getByTestId('count-start')).toHaveTextContent('CONNECTORS.COUNT.RECOUNT');
    expect(screen.queryByTestId('count-totals')).toBeNull();
    expect(screen.getByTestId('start-copy')).toBeDisabled();
    expect(screen.getByTestId('count-start')).toBeDisabled();
  });

  it('does not offer a count while the sync history is still loading', () => {
    mocks.history = { data: undefined, isLoading: true };
    render(<ConnectorCountPanel connector={connector()} />);
    expect(screen.queryByTestId('count-none-yet')).toBeNull();
    expect(screen.getByTestId('count-start')).toBeDisabled();
  });

  it('a failed count says so and can be run again', () => {
    mocks.history = { data: [countEntry({ status: 'failed', stats: {} })], isLoading: false };
    render(<ConnectorCountPanel connector={connector()} />);
    expect(screen.getByTestId('count-failed')).toBeInTheDocument();
    expect(screen.getByTestId('start-copy')).toBeDisabled();
    expect(screen.getByTestId('count-start')).not.toBeDisabled();
  });

  it('a copy sync is not read as a count', () => {
    mocks.history = {
      data: [countEntry({ mode: 'copy', syncId: 'copy-1' })],
      isLoading: false,
    };
    render(<ConnectorCountPanel connector={connector()} />);
    expect(screen.getByTestId('count-none-yet')).toBeInTheDocument();
    expect(screen.getByTestId('start-copy')).toBeDisabled();
  });

  it('a count that reports no size still allows a copy and says the size is not reported', () => {
    mocks.history = {
      data: [countEntry({ stats: { totalObjectsScanned: 4 } })],
      isLoading: false,
    };
    render(<ConnectorCountPanel connector={connector()} />);
    expect(screen.getByTestId('count-size')).toHaveTextContent('CONNECTORS.COUNT.NOT_REPORTED');
    fireEvent.click(screen.getByTestId('start-copy'));
    expect(screen.getByTestId('start-copy-confirm-body')).toHaveTextContent(
      'CONNECTORS.COUNT.CONFIRM_BODY_NO_SIZE'
    );
  });
});
