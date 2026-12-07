/**
 * SyncFailures: a sync's failed objects at any scale. Summary counts by reason and by
 * top-level prefix, Retry all / Retry these (background), the current run's
 * progress, and the object list on demand with Retry per object.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render as rtlRender, screen, cleanup, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { ReactElement } from 'react';
import { AbilityContext, createAbilityFor } from '@/authorization';

const apiGet = vi.fn();
const apiPost = vi.fn();
vi.mock('@/shared/api', async (orig) => {
  const real = await orig<typeof import('@/shared/api')>();
  return {
    ...real,
    api: {
      ...real.api,
      get: (...a: unknown[]) => apiGet(...a),
      post: (...a: unknown[]) => apiPost(...a),
    },
  };
});

import { SyncFailures } from '../SyncFailures';

const SUMMARY = {
  total: 20050,
  byStatus: { failed: 20000, retrying: 50 },
  byReason: [
    { reason: 'asset lookup returned 503', count: 20000, failed: 19950 },
    { reason: 'RuntimeError: boom', count: 50, failed: 50 },
  ],
  byPrefix: [
    { prefix: 'images/', count: 20000, failed: 19950 },
    { prefix: 'video/', count: 50, failed: 50 },
  ],
  complete: true,
  run: null as null | Record<string, unknown>,
};
const PAGE = {
  items: [
    {
      key: 'images/a.png',
      reason: 'asset lookup returned 503',
      status: 'failed',
      attempts: 1,
      failedAt: 't',
    },
  ],
  nextCursor: null,
};

let lastClient: QueryClient;
function render(ui: ReactElement, scopes: string[]) {
  const ability = createAbilityFor({
    userId: 'u',
    tenantId: 't',
    email: 'e@x',
    scopes,
    teams: [],
    roles: [],
  });
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  lastClient = qc;
  return rtlRender(
    <QueryClientProvider client={qc}>
      <AbilityContext.Provider value={ability}>{ui}</AbilityContext.Provider>
    </QueryClientProvider>
  );
}

let summary: Omit<typeof SUMMARY, 'byStatus'> & { byStatus: Record<string, number> } = SUMMARY;
beforeEach(() => {
  summary = SUMMARY;
  apiGet.mockImplementation((url: string) =>
    Promise.resolve({ data: url.includes('/summary') ? summary : PAGE })
  );
  apiPost.mockResolvedValue({ data: { background: true, runId: 'r1' } });
});
afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

const SYNC = ['connectors:read', 'connectors:sync'];

describe('SyncFailures', () => {
  it('summarizes the failures by reason and by prefix', async () => {
    render(<SyncFailures connectorId="c1" jobId="j1" errorCount={20050} />, ['connectors:read']);
    const reasons = await screen.findByTestId('failures-by-reason');
    expect(screen.getByText(/20,050/)).toBeInTheDocument();
    expect(within(reasons).getByText('asset lookup returned 503')).toBeInTheDocument();
    expect(within(reasons).getByText('20,000')).toBeInTheDocument();
    expect(
      within(screen.getByTestId('failures-by-prefix')).getByText('video/')
    ).toBeInTheDocument();
  });

  it('retries everything in the background', async () => {
    const user = userEvent.setup();
    render(<SyncFailures connectorId="c1" jobId="j1" errorCount={20050} />, SYNC);
    await user.click(await screen.findByRole('button', { name: /retry all/i }));
    await waitFor(() =>
      expect(apiPost).toHaveBeenCalledWith('connectors/c1/sync/j1/failures/retry', {})
    );
  });

  it('retries one reason or one prefix', async () => {
    const user = userEvent.setup();
    render(<SyncFailures connectorId="c1" jobId="j1" errorCount={20050} />, SYNC);
    await screen.findByTestId('failures-by-reason');
    await user.click(screen.getByRole('button', { name: /retry reason RuntimeError: boom/i }));
    await waitFor(() =>
      expect(apiPost).toHaveBeenCalledWith('connectors/c1/sync/j1/failures/retry', {
        reason: 'RuntimeError: boom',
      })
    );
    await user.click(screen.getByRole('button', { name: /retry prefix video\//i }));
    await waitFor(() =>
      expect(apiPost).toHaveBeenCalledWith('connectors/c1/sync/j1/failures/retry', {
        prefix: 'video/',
      })
    );
  });

  it('shows the running retry and disables starting another', async () => {
    summary = {
      ...SUMMARY,
      run: { runId: 'r1', status: 'running', queued: 12000, scanned: 15000, prefix: 'images/' },
    };
    render(<SyncFailures connectorId="c1" jobId="j1" errorCount={20050} />, SYNC);
    expect(await screen.findByTestId('retry-run')).toHaveTextContent('12,000');
    expect(screen.getByRole('button', { name: /retry all/i })).toBeDisabled();
  });

  it('lists objects only when opened, with retry per object', async () => {
    const user = userEvent.setup();
    render(<SyncFailures connectorId="c1" jobId="j1" errorCount={20050} />, SYNC);
    await screen.findByTestId('failures-by-reason');
    expect(screen.queryByText('images/a.png')).not.toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: /show objects/i }));
    expect(await screen.findByText('images/a.png')).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: /retry images\/a.png/i }));
    await waitFor(() =>
      expect(apiPost).toHaveBeenCalledWith('connectors/c1/sync/j1/failures/retry', {
        keys: ['images/a.png'],
      })
    );
  });

  it('offers no retry without the sync permission', async () => {
    render(<SyncFailures connectorId="c1" jobId="j1" errorCount={20050} />, ['connectors:read']);
    await screen.findByTestId('failures-by-reason');
    expect(screen.queryByRole('button', { name: /retry/i })).not.toBeInTheDocument();
  });

  it('renders nothing when the sync had no errors', () => {
    const { container } = render(<SyncFailures connectorId="c1" jobId="j1" errorCount={0} />, [
      'connectors:read',
    ]);
    expect(container).toBeEmptyDOMElement();
    expect(apiGet).not.toHaveBeenCalled();
  });

  it('disappears once nothing is left and no run is going', async () => {
    summary = {
      ...SUMMARY,
      total: 0,
      byStatus: {},
      byReason: [],
      byPrefix: [],
      run: { runId: 'r1', status: 'completed', queued: 5, scanned: 5 },
    };
    render(<SyncFailures connectorId="c1" jobId="j1" errorCount={3} />, SYNC);
    await waitFor(() => expect(apiGet).toHaveBeenCalled());
    await waitFor(() => expect(screen.queryByTestId('sync-failures')).not.toBeInTheDocument());
  });

  it('refreshes the progress line and the history row when the count changes', async () => {
    render(<SyncFailures connectorId="c1" jobId="j1" errorCount={20050} />, SYNC);
    await screen.findByTestId('failures-by-reason');
    const spy = vi.spyOn(lastClient, 'invalidateQueries');
    summary = { ...SUMMARY, total: 5000, byStatus: { failed: 5000 } };
    await lastClient.refetchQueries({
      queryKey: ['connectors', 'sync', 'failures', 'c1', 'j1', 'summary'],
    });
    await waitFor(() => {
      const keys = spy.mock.calls.map((c) => JSON.stringify(c[0]?.queryKey));
      expect(keys.some((k) => k?.includes('"pipeline","c1","j1"'))).toBe(true);
      expect(keys.some((k) => k?.includes('"history","c1"'))).toBe(true);
    });
  });
});
