/**
 * A sync run by the connector's own worker: the live view reads only the job status and
 * its failures (the batch, pipeline and logs routes answer 409 for it), and the confirm
 * dialog describes a walk of the watched folders, not a bucket scope.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, render, screen, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { ReactNode } from 'react';

const apiGet = vi.fn();
vi.mock('@/shared/api', async (orig) => {
  const real = await orig<typeof import('@/shared/api')>();
  return { ...real, api: { ...real.api, get: (...a: unknown[]) => apiGet(...a) } };
});

vi.mock('@/i18n', () => ({
  useI18n: () => ({ t: (key: string) => key }),
}));

vi.mock('@/authorization', () => ({
  PermissionGate: ({ children }: { children: ReactNode }) => <>{children}</>,
}));

import { SyncJobLiveView } from '../SyncJobLiveView';
import { SyncConfirmDialog } from '../SyncConfirmDialog';

function withClient(ui: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={client}>{ui}</QueryClientProvider>);
}

beforeEach(() => {
  apiGet.mockImplementation((url: string) => {
    if (url === 'connectors/conn-1/sync/job-1') {
      return Promise.resolve({
        data: {
          jobId: 'job-1',
          connectorId: 'conn-1',
          status: 'processing',
          statusMessage: 'Walking Marketing',
          progressPct: 40,
          stats: {},
          createdAt: '2026-12-09T00:00:00Z',
        },
      });
    }
    if (url.includes('/failures/summary')) {
      return Promise.resolve({
        data: { total: 0, byStatus: {}, byReason: [], byPrefix: [], complete: true, run: null },
      });
    }
    return Promise.reject(new Error(`unexpected ${url}`));
  });
});

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

describe('a worker-engine sync', () => {
  it('shows the reported progress and never asks for the batch views', async () => {
    withClient(
      <SyncJobLiveView
        connectorId="conn-1"
        jobId="job-1"
        engine="worker"
        stats={{ objectsProcessed: 40, objectsTotal: 100, errors: 0 }}
      />
    );

    expect(screen.getByTestId('sync-worker-view')).toBeInTheDocument();
    expect(screen.getByTestId('sync-progress')).toHaveTextContent('40 / 100 (40%)');
    expect(await screen.findByText('Walking Marketing')).toBeInTheDocument();
    await waitFor(() => expect(apiGet).toHaveBeenCalled());
    for (const [url] of apiGet.mock.calls) {
      expect(url).not.toMatch(/\/(pipeline|logs|batch)$/);
    }
    expect(screen.queryByTestId('stage-batch')).not.toBeInTheDocument();
  });
});

describe('confirming a sync', () => {
  const base = { name: 'Box files', objectCount: 0, config: { destinationPrefix: 'x/' } };

  it('describes a walk of the watched folders for a worker-engine type', () => {
    render(
      <SyncConfirmDialog
        connector={{ ...base, capabilities: ['poll', 'sources', 'sync'] }}
        isOpen
        onClose={vi.fn()}
        onConfirm={vi.fn()}
      />
    );
    expect(screen.getByText('CONNECTORS.SYNC_CONFIRM.WORKER_DESCRIPTION')).toBeInTheDocument();
    expect(screen.queryByTestId('sync-confirm-scope')).not.toBeInTheDocument();
  });

  it('keeps the bucket scope for a batch-engine type', () => {
    render(
      <SyncConfirmDialog
        connector={{ ...base, config: { bucketName: 'media' }, capabilities: ['browse', 'sync'] }}
        isOpen
        onClose={vi.fn()}
        onConfirm={vi.fn()}
      />
    );
    expect(screen.getByTestId('sync-confirm-scope')).toHaveTextContent('s3://media/');
  });
});
