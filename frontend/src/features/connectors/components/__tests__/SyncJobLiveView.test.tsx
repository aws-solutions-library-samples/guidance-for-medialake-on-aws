/**
 * SyncJobLiveView: one sync, stage by stage, with the drain estimate, the shared
 * consumer's live settings (editable by platform operators only) and recent logs.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render as rtlRender, screen, cleanup, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { ReactElement } from 'react';
import { AbilityContext, createAbilityFor } from '@/authorization';

const apiGet = vi.fn();
const apiPut = vi.fn();
vi.mock('@/shared/api', async (orig) => {
  const real = await orig<typeof import('@/shared/api')>();
  return {
    ...real,
    api: {
      ...real.api,
      get: (...a: unknown[]) => apiGet(...a),
      put: (...a: unknown[]) => apiPut(...a),
    },
  };
});

import { SyncJobLiveView } from '../SyncJobLiveView';

const PIPELINE = {
  jobId: 'job-1',
  connectorId: 'conn-1',
  status: 'processing',
  live: true,
  manifestMode: 'generated',
  elapsedSeconds: 600,
  progress: { total: 1000, processed: 400, errors: 2, remaining: 600 },
  stages: [
    { id: 'batch', status: 'Active', batchJobId: 'b-1' },
    { id: 'intake', functionName: 'x2-dev-sync-intake-x', exists: true, reservedConcurrency: 300 },
    {
      id: 'workQueue',
      visible: 300,
      inFlight: 50,
      delayed: 0,
      oldestAgeSeconds: 120,
      backlog: 350,
      deadLetter: 0,
    },
    {
      id: 'consumer',
      maxConcurrency: 100,
      batchSize: 10,
      batchingWindowSeconds: 1,
      reservedConcurrency: null,
      lookupConcurrency: 8,
      enabled: true,
    },
    { id: 'ingestion', visible: 10, inFlight: 5, delayed: 0, oldestAgeSeconds: 30, backlog: 15 },
  ],
  drain: {
    etaSeconds: 120,
    ratePerSecond: 5,
    oldestMessageAgeSeconds: 120,
    retentionSeconds: 1209600,
    retentionLeftSeconds: 1209480,
    requiredRatePerSecond: 0.0005,
    withinRetention: true,
  },
};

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
  return rtlRender(
    <QueryClientProvider client={qc}>
      <AbilityContext.Provider value={ability}>{ui}</AbilityContext.Provider>
    </QueryClientProvider>
  );
}

beforeEach(() => {
  apiGet.mockImplementation((url: string) => {
    if (url.endsWith('/pipeline')) return Promise.resolve({ data: PIPELINE });
    if (url.includes('/logs')) {
      return Promise.resolve({
        data: {
          available: true,
          lines: [
            {
              timestamp: 1795434600000,
              source: 'intake',
              message: 'Sync intake batch job-1 queued 10',
            },
          ],
        },
      });
    }
    return Promise.reject(new Error(`unexpected ${url}`));
  });
  apiPut.mockResolvedValue({ data: { ...PIPELINE.stages[3], maxConcurrency: 250 } });
});
afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

describe('SyncJobLiveView', () => {
  it('shows every stage of the running sync', async () => {
    render(<SyncJobLiveView connectorId="conn-1" jobId="job-1" />, ['connectors:read']);
    expect(await screen.findByTestId('stage-workQueue')).toHaveTextContent('350');
    expect(screen.getByTestId('stage-intake')).toHaveTextContent('300');
    expect(screen.getByTestId('stage-consumer')).toHaveTextContent('100');
    expect(screen.getByTestId('stage-ingestion')).toHaveTextContent('15');
    expect(screen.getByTestId('sync-progress')).toHaveTextContent('400');
    expect(screen.getByTestId('sync-progress')).toHaveTextContent('1,000');
  });

  it('warns when the backlog would outlive the 14-day retention', async () => {
    apiGet.mockImplementation((url: string) =>
      url.endsWith('/pipeline')
        ? Promise.resolve({
            data: { ...PIPELINE, drain: { ...PIPELINE.drain, withinRetention: false } },
          })
        : Promise.resolve({ data: { available: true, lines: [] } })
    );
    render(<SyncJobLiveView connectorId="conn-1" jobId="job-1" />, ['connectors:read']);
    expect(await screen.findByRole('alert')).toBeInTheDocument();
  });

  it('shows recent log lines while the sync runs', async () => {
    render(<SyncJobLiveView connectorId="conn-1" jobId="job-1" />, ['connectors:read']);
    expect(await screen.findByText(/Sync intake batch job-1 queued 10/)).toBeInTheDocument();
  });

  it('does not offer the consumer settings to a tenant admin', async () => {
    render(<SyncJobLiveView connectorId="conn-1" jobId="job-1" />, ['*:*']);
    await screen.findByTestId('stage-consumer');
    expect(screen.queryByRole('button', { name: /apply/i })).not.toBeInTheDocument();
  });

  it('lets a platform operator change the consumer concurrency', async () => {
    const user = userEvent.setup();
    render(<SyncJobLiveView connectorId="conn-1" jobId="job-1" />, [
      'connectors:read',
      'platform.console:execute',
    ]);
    const input = await screen.findByLabelText(/max concurrency/i);
    await user.clear(input);
    await user.type(input, '250');
    await user.click(screen.getByRole('button', { name: /apply/i }));
    await waitFor(() =>
      expect(apiPut).toHaveBeenCalledWith('connectors/sync-consumer', { maxConcurrency: 250 })
    );
  });

  it('shows a finished sync without live sections', async () => {
    apiGet.mockImplementation((url: string) =>
      url.endsWith('/pipeline')
        ? Promise.resolve({ data: { ...PIPELINE, status: 'completed', live: false } })
        : Promise.resolve({ data: { available: false, lines: [] } })
    );
    render(<SyncJobLiveView connectorId="conn-1" jobId="job-1" />, [
      'connectors:read',
      'platform.console:execute',
    ]);
    await screen.findByTestId('sync-progress');
    expect(screen.queryByTestId('sync-logs')).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /apply/i })).not.toBeInTheDocument();
  });
});

describe('SyncJobLiveView settings note', () => {
  it('says live changes stay until changed again, not until the next deploy', async () => {
    render(<SyncJobLiveView connectorId="conn-1" jobId="job-1" />, [
      'connectors:read',
      'platform.console:execute',
    ]);
    const note = await screen.findByText(/every running sync/i);
    expect(note.textContent).not.toMatch(/next deploy restores/i);
  });

  it('lays the five stages out in a wrapping grid', async () => {
    render(<SyncJobLiveView connectorId="conn-1" jobId="job-1" />, ['connectors:read']);
    const grid = (await screen.findByTestId('stage-batch')).parentElement!;
    expect(grid.className).toMatch(/auto-fit|flex-wrap/);
  });
});
