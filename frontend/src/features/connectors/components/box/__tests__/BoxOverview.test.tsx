import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import type { ReactNode } from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { Connector, SyncHistoryEntry } from '../../../types';

const mocks = vi.hoisted(() => ({
  stats: undefined as unknown,
  statsState: { isLoading: false, isError: false },
  refetch: vi.fn(),
  destinationName: 'Media intake' as string | undefined,
  retryMutate: vi.fn(),
  retryPending: false,
}));

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, params?: Record<string, unknown>) =>
      params && !('defaultValue' in params) ? `${key}:${JSON.stringify(params)}` : key,
  }),
}));
vi.mock('@tanstack/react-router', () => ({
  Link: ({
    children,
    params,
    ...rest
  }: {
    children: ReactNode;
    params: { connectorId: string };
  }) => (
    <a href={`/settings/connectors/${params.connectorId}`} {...rest}>
      {children}
    </a>
  ),
}));
vi.mock('@/authorization', () => ({
  PermissionGate: ({ children }: { children: ReactNode }) => <>{children}</>,
}));
vi.mock('../../../api/stats', () => ({
  useConnectorStats: () => ({
    data: mocks.stats,
    refetch: mocks.refetch,
    ...mocks.statsState,
  }),
  useRetryAssetUpdates: () => ({ mutate: mocks.retryMutate, isPending: mocks.retryPending }),
}));
vi.mock('@/shared/components/ui/primitives', async (importOriginal) => {
  const actual = await importOriginal<Record<string, unknown>>();
  return { ...actual, toast: { success: vi.fn(), error: vi.fn() } };
});
vi.mock('../../../api', () => ({
  useConnector: (id: string) => ({
    data:
      id && mocks.destinationName ? { connectorId: id, name: mocks.destinationName } : undefined,
  }),
}));
vi.mock('@/shared/components/integrations/IntegrationSignInState', () => ({
  IntegrationSignInState: ({ integrationId }: { integrationId: string }) => (
    <div data-testid="sign-in" data-integration={integrationId} />
  ),
}));
vi.mock('../../SyncFailures', () => ({
  SyncFailures: ({ jobId, errorCount }: { jobId: string; errorCount: number }) => (
    <div data-testid="sync-failures" data-job={jobId} data-errors={errorCount} />
  ),
}));

import { BoxOverview } from '../BoxOverview';

const connector = {
  connectorId: 'box-1',
  connectorType: 'box',
  status: 'active',
  config: { integrationId: 'int-box', destinationConnectorId: 's3-1' },
} as unknown as Connector;

const stats = {
  files: {
    tracked: 1200,
    copied: 1000,
    copying: 150,
    failed: 7,
    removedAtSource: 43,
    notCopied: 0,
    bytesCopied: 5 * 1024 * 1024,
    exact: true,
  },
  openCopies: 4,
  changes: {
    lastCheckedAt: new Date(Date.now() - 120_000).toISOString(),
    behindSeconds: 120,
    pollIntervalMinutes: 1,
    lastError: null,
  },
  lastFullWalkAt: null,
  watchedFolders: 3,
  webhooks: {
    mode: 'poll',
    expected: 0,
    active: 0,
    rootWatched: false,
    lastNotificationAt: null,
    lastCheckedAt: null,
    problems: [],
    fallback: null,
  },
  destination: { connectorId: 's3-1', bucket: 'intake-bucket', prefix: 'shared/box/ab12/' },
};

function renderOverview(history: SyncHistoryEntry[] = [], overrides = {}) {
  const props = {
    connector,
    syncHistory: history,
    canSyncNow: true,
    onSyncNow: vi.fn(),
    onOpenSources: vi.fn(),
    ...overrides,
  };
  render(<BoxOverview {...props} />);
  return props;
}

afterEach(() => {
  cleanup();
  mocks.stats = undefined;
  mocks.statsState = { isLoading: false, isError: false };
  mocks.destinationName = 'Media intake';
  mocks.refetch.mockClear();
  mocks.retryMutate.mockReset();
  mocks.retryPending = false;
});

describe('BoxOverview', () => {
  it('shows the counts by state, the data copied and the open copies', () => {
    mocks.stats = stats;
    renderOverview();

    expect(screen.getByTestId('box-files-tracked')).toHaveTextContent('1,200');
    expect(screen.getByTestId('box-files-copied')).toHaveTextContent('1,000');
    expect(screen.getByTestId('box-files-copying')).toHaveTextContent('150');
    expect(screen.getByTestId('box-files-copying')).toHaveTextContent('"count":4');
    expect(screen.getByTestId('box-files-failed')).toHaveTextContent('7');
    expect(screen.getByTestId('box-files-removed')).toHaveTextContent('43');
    expect(screen.getByTestId('box-bytes-copied')).toHaveTextContent('5');
    expect(screen.getByTestId('box-watched-folders')).toHaveTextContent('3');
  });

  it('says a count is a floor when the worker capped it', () => {
    mocks.stats = { ...stats, files: { ...stats.files, exact: false } };
    renderOverview();
    expect(screen.getByTestId('box-files-tracked')).toHaveTextContent(
      'CONNECTORS.BOX.OVERVIEW.AT_LEAST'
    );
  });

  it('shows the destination connector by name, linked, with the bucket and path', () => {
    mocks.stats = stats;
    renderOverview();

    const link = screen.getByTestId('box-destination-link');
    expect(link).toHaveTextContent('Media intake');
    expect(link).toHaveAttribute('href', '/settings/connectors/s3-1');
    const panel = screen.getByTestId('box-destination');
    expect(panel).toHaveTextContent('intake-bucket');
    expect(panel).toHaveTextContent('shared/box/ab12/');
  });

  it('shows the change check interval and says never when nothing has been walked', () => {
    mocks.stats = stats;
    renderOverview();
    const panel = screen.getByTestId('box-changes');
    expect(panel).toHaveTextContent('"count":1');
    expect(panel).toHaveTextContent('CONNECTORS.BOX.OVERVIEW.NEVER');
  });

  describe('asset updates that gave up', () => {
    const withFailed = (assetUpdateFailed: number) => ({
      ...stats,
      files: { ...stats.files, assetUpdateFailed },
    });

    it('shows the count and a Retry button that runs the retry', () => {
      mocks.stats = withFailed(4);
      renderOverview();
      expect(screen.getByTestId('box-asset-updates-count')).toHaveTextContent('4');
      fireEvent.click(screen.getByTestId('box-asset-updates-retry'));
      expect(mocks.retryMutate).toHaveBeenCalledTimes(1);
    });

    it('offers to run again while the worker says more remain', () => {
      mocks.stats = withFailed(250);
      mocks.retryMutate.mockImplementation(
        (_arg: unknown, options: { onSuccess: (r: unknown) => void }) =>
          options.onSuccess({ requeued: 200, more: true })
      );
      renderOverview();
      expect(screen.getByTestId('box-asset-updates-retry')).toHaveTextContent(
        'CONNECTORS.BOX.OVERVIEW.ASSET_UPDATES_RETRY'
      );
      fireEvent.click(screen.getByTestId('box-asset-updates-retry'));
      expect(screen.getByTestId('box-asset-updates-retry')).toHaveTextContent(
        'CONNECTORS.BOX.OVERVIEW.ASSET_UPDATES_RETRY_MORE'
      );
    });

    it('has no Retry button when none gave up', () => {
      mocks.stats = withFailed(0);
      renderOverview();
      expect(screen.getByTestId('box-asset-updates-count')).toHaveTextContent('0');
      expect(screen.queryByTestId('box-asset-updates-retry')).toBeNull();
    });

    it('shows nothing when the worker does not report the count', () => {
      mocks.stats = stats;
      renderOverview();
      expect(screen.queryByTestId('box-asset-updates-failed')).toBeNull();
    });
  });

  describe('webhooks', () => {
    const hooked = {
      ...stats,
      webhooks: {
        mode: 'webhook',
        expected: 3,
        active: 2,
        rootWatched: false,
        lastNotificationAt: new Date(Date.now() - 30_000).toISOString(),
        lastCheckedAt: new Date(Date.now() - 90_000).toISOString(),
        problems: [{ folder: '30', code: 'WEBHOOK_REFUSED' }],
      },
    };

    it('says changes are checked on a schedule in poll mode, with no webhook numbers', () => {
      mocks.stats = stats;
      renderOverview();
      const panel = screen.getByTestId('box-webhooks');
      expect(panel).toHaveTextContent('CONNECTORS.BOX.OVERVIEW.MODE_POLL');
      expect(screen.queryByTestId('box-webhooks-count')).toBeNull();
      expect(screen.queryByTestId('box-webhooks-pending')).toBeNull();
      expect(screen.queryByTestId('box-webhooks-root-note')).toBeNull();
    });

    it('shows how many webhooks stand of those expected, the last notification and the folders without one', () => {
      mocks.stats = hooked;
      renderOverview();
      const panel = screen.getByTestId('box-webhooks');
      expect(panel).toHaveTextContent('CONNECTORS.BOX.OVERVIEW.MODE_WEBHOOK');
      expect(screen.getByTestId('box-webhooks-count')).toHaveTextContent('"active":2,"expected":3');
      expect(panel).toHaveTextContent('CONNECTORS.BOX.OVERVIEW.LAST_NOTIFICATION');
      expect(screen.getByTestId('box-webhook-problem')).toHaveTextContent('"folder":"30"');
      expect(screen.getByTestId('box-webhook-problem')).toHaveTextContent('WEBHOOK_REFUSED');
    });

    it('says webhook mode is being set up while the worker still polls', () => {
      mocks.stats = stats;
      renderOverview([], {
        connector: { ...connector, config: { ...connector.config, ingestMode: 'webhook' } },
      });
      expect(screen.getByTestId('box-webhooks-pending')).toBeInTheDocument();
    });

    it('says a root watch in webhook mode has a webhook on each top-level folder', () => {
      mocks.stats = {
        ...hooked,
        changes: { ...hooked.changes, pollIntervalMinutes: 5 },
        webhooks: { ...hooked.webhooks, expected: 4, active: 4, rootWatched: true, problems: [] },
      };
      renderOverview();
      expect(screen.getByTestId('box-webhooks-root-note')).toHaveTextContent(
        'CONNECTORS.BOX.OVERVIEW.ROOT_NOTE_WEBHOOK'
      );
      expect(screen.queryByTestId('box-webhooks-fallback')).toBeNull();
    });

    it('says the check alone finds changes, and why, when the worker fell back', () => {
      mocks.stats = {
        ...hooked,
        changes: { ...hooked.changes, pollIntervalMinutes: 5 },
        webhooks: {
          ...hooked.webhooks,
          expected: 0,
          active: 0,
          rootWatched: true,
          problems: [],
          fallback: { code: 'WEBHOOK_LIMIT', message: 'More than 1000', folders: 1203 },
        },
      };
      renderOverview();
      expect(screen.getByTestId('box-webhooks-fallback')).toHaveTextContent(
        'CONNECTORS.BOX.OVERVIEW.FALLBACK.WEBHOOK_LIMIT'
      );
      expect(screen.getByTestId('box-webhooks-root-note')).toHaveTextContent(
        'CONNECTORS.BOX.OVERVIEW.ROOT_NOTE'
      );
      expect(screen.getByTestId('box-webhooks-root-note')).not.toHaveTextContent('_WEBHOOK');
    });

    it('says a watch on All Files stays on the change list, with the interval', () => {
      mocks.stats = {
        ...hooked,
        changes: { ...hooked.changes, pollIntervalMinutes: 5 },
        webhooks: { ...hooked.webhooks, expected: 0, active: 0, rootWatched: true, problems: [] },
      };
      renderOverview();
      expect(screen.getByTestId('box-webhooks-root-note')).toHaveTextContent('"count":5');
    });
  });

  it('shows the Box account sign-in of the connector integration', () => {
    mocks.stats = stats;
    renderOverview();
    expect(screen.getByTestId('sign-in')).toHaveAttribute('data-integration', 'int-box');
  });

  it('starts a sync and opens the folders from the sync panel', () => {
    mocks.stats = stats;
    const props = renderOverview();
    fireEvent.click(screen.getByTestId('box-sync-now'));
    fireEvent.click(screen.getByTestId('box-open-folders'));
    expect(props.onSyncNow).toHaveBeenCalledTimes(1);
    expect(props.onOpenSources).toHaveBeenCalledTimes(1);
  });

  it('disables Sync now while the connector cannot sync', () => {
    mocks.stats = stats;
    renderOverview([], { canSyncNow: false });
    expect(screen.getByTestId('box-sync-now')).toBeDisabled();
  });

  it('offers the existing retry for the latest sync that had failures', () => {
    mocks.stats = stats;
    const entry = (syncId: string, errors: number) =>
      ({
        syncId,
        status: 'completed',
        startedAt: '2026-12-09T00:00:00Z',
        stats: { errors },
      }) as unknown as SyncHistoryEntry;
    renderOverview([entry('s-new', 0), entry('s-old', 3)]);
    const failures = screen.getByTestId('sync-failures');
    expect(failures).toHaveAttribute('data-job', 's-old');
    expect(failures).toHaveAttribute('data-errors', '3');
  });

  it('says no copy failed when no sync had failures', () => {
    mocks.stats = stats;
    renderOverview([]);
    expect(screen.queryByTestId('sync-failures')).toBeNull();
    expect(screen.getByTestId('box-copy-failures')).toHaveTextContent(
      'CONNECTORS.BOX.OVERVIEW.NO_COPY_FAILURES'
    );
  });

  it('says the statistics could not be read, and reads them again on Retry', () => {
    mocks.statsState = { isLoading: false, isError: true };
    renderOverview();
    expect(screen.getByRole('alert')).toHaveTextContent('CONNECTORS.BOX.OVERVIEW.LOAD_FAILED');
    expect(screen.queryByTestId('box-files-tracked')).toBeNull();
    // The sign-in, sync and failures panels do not depend on the worker's answer.
    expect(screen.getByTestId('box-account')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'common:ACTIONS.RETRY' }));
    expect(mocks.refetch).toHaveBeenCalled();
  });
});
