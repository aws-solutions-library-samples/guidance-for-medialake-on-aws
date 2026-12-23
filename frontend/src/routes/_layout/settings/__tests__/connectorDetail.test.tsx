/**
 * The connector detail page knows no connector type.
 *
 * Its settings are read through the declaration of the version the connector runs —
 * the identity (the settings fixed at create) in the header panel, every setting on
 * Configuration — and each tab and action is offered by the capability that answers
 * it: Explorer and Test Connectivity by `browse`, Sync by `sync`, the uploads chip by
 * `upload`. A managed connector is never offered for deletion.
 */

import { cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import type { ReactNode } from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { ConnectorDetail } from '@/features/connectors/types';
import {
  FEED_ENDPOINT,
  feedConnector,
  s3Connector,
  tamsConnector,
} from '@/features/connectors/__tests__/catalogFixtures';

const mocks = vi.hoisted(() => ({
  connector: undefined as unknown,
  search: {} as Record<string, unknown>,
  syncHistoryIds: [] as string[],
  health: undefined as unknown,
  metrics: undefined as unknown,
  dlqSummary: undefined as unknown,
  invocations: undefined as unknown,
  sources: undefined as unknown,
  sourcesReadFor: [] as Array<string | undefined>,
  chartSeries: [] as unknown[],
  debugProps: undefined as Record<string, unknown> | undefined,
  navigate: vi.fn(),
  connectorOptions: undefined as Record<string, unknown> | undefined,
  retry: vi.fn(),
  live: null as { isLive: boolean } | null,
}));

vi.mock('@tanstack/react-router', () => ({
  createFileRoute: () => (config: Record<string, unknown>) => ({
    ...config,
    useParams: () => ({ connectorId: 'conn-1' }),
    useSearch: () => mocks.search,
  }),
  useNavigate: () => mocks.navigate,
}));

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, values?: Record<string, unknown>) =>
      values && !('defaultValue' in values) ? `${key}:${JSON.stringify(values)}` : key,
  }),
}));

vi.mock('framer-motion', () => ({
  motion: {
    div: ({ children, ...props }: Record<string, unknown>) => {
      const rest = { ...props };
      for (const key of ['initial', 'animate', 'transition']) delete rest[key];
      return <div {...rest}>{children as ReactNode}</div>;
    },
  },
}));

vi.mock('@/utils/logger', () => ({
  logger: { info: vi.fn(), debug: vi.fn(), warn: vi.fn(), error: vi.fn() },
}));

vi.mock('@/authorization', () => ({
  PermissionGate: ({ children }: { children: ReactNode }) => <>{children}</>,
  RequirePermission: ({ children }: { children: ReactNode }) => <>{children}</>,
}));

// The upload-access controls (shown beside an upload-enabled connector's settings) read
// their own endpoints; this page's tests are about the page, not those controls.
vi.mock('@/features/uploads', () => ({
  UploadAccessControl: () => null,
  ConnectorAliasesAccess: () => null,
}));

vi.mock('@/shared/components/charts', () => ({
  TimeSeriesChart: ({ series }: { series: unknown[] }) => {
    mocks.chartSeries = series;
    return null;
  },
}));

const mutation = { mutate: vi.fn(), mutateAsync: vi.fn(), isPending: false };
vi.mock('@/features/connectors/api', () => ({
  useConnector: (_id: string, options?: Record<string, unknown>) => {
    mocks.connectorOptions = options;
    return { data: mocks.connector, isLoading: false, error: null };
  },
  useProvisionConnector: () => ({ mutate: mocks.retry, isPending: false }),
  useActiveSyncJob: () => undefined,
  useSyncHistory: (id: string) => {
    mocks.syncHistoryIds.push(id);
    return { data: [] };
  },
  useConnectorVersionStatus: () => ({ data: undefined }),
  useConnectorHealth: () => ({ data: mocks.health }),
  useConnectorMetrics: () => ({ data: mocks.metrics }),
  useInvocations: () => ({ data: mocks.invocations }),
  useDlqSummary: () => ({ data: mocks.dlqSummary }),
  useTriggerSync: () => mutation,
  useTestConnectivity: () => mutation,
  useRollbackConnector: () => mutation,
  useUpdateConnector: () => mutation,
}));

vi.mock('@/features/connectors/hooks/useConnectorQueueLive', () => ({
  useConnectorLive: () => mocks.live,
}));
vi.mock('@/features/connectors/components/ConnectorEditModal', () => ({
  ConnectorEditModal: () => null,
}));
vi.mock('@/features/connectors/components/ConnectorLiveBadge', () => ({
  ConnectorLiveBadge: () => null,
}));
vi.mock('@/features/connectors/components/UpgradeVersionModal', () => ({
  UpgradeVersionModal: () => null,
}));
vi.mock('@/features/connectors/components/DeleteConnectorDialog', () => ({
  DeleteConnectorDialog: () => null,
}));
vi.mock('@/features/connectors/components/ConnectorSyncProgress', () => ({
  ConnectorSyncProgress: () => null,
}));
vi.mock('@/features/connectors/components/explorer', () => ({
  ConnectorExplorer: () => <div data-testid="explorer" />,
  objectStorageUri: (_connector: unknown, key: string) => key,
}));
vi.mock('@/features/connectors/api/sources', () => ({
  useConnectorSources: (id: string | undefined) => {
    mocks.sourcesReadFor.push(id);
    return { data: id ? mocks.sources : undefined };
  },
}));
vi.mock('@/features/connectors/components/debug', () => ({
  DebugConsole: (props: Record<string, unknown>) => {
    mocks.debugProps = props;
    return null;
  },
}));
vi.mock('@/features/connectors/components/sources', () => ({
  ConnectorSourcesSection: ({ connectorId }: { connectorId: string }) => (
    <div data-testid="sources-section" data-connector-id={connectorId} />
  ),
}));

vi.mock('@/features/connectors/components/box/BoxOverview', () => ({
  BoxOverview: () => <div data-testid="box-overview" />,
}));
vi.mock('@/features/connectors/components/CopiesOverview', () => ({
  CopiesOverview: () => <div data-testid="copies-overview" />,
}));

import { Route } from '../connectors.$connectorId';

const Page = (Route as unknown as { component: () => React.ReactElement }).component;

function renderPage(connector: ConnectorDetail, search: Record<string, unknown> = {}) {
  mocks.connector = connector;
  mocks.search = search;
  return render(<Page />);
}

/** The text of one settings row (label and value), by setting path, within `root`. */
const row = (root: HTMLElement, path: string) =>
  root.querySelector(`[data-setting="${path}"]`)?.textContent ?? null;

afterEach(() => {
  cleanup();
  mocks.connector = undefined;
  mocks.search = {};
  mocks.syncHistoryIds = [];
  mocks.health = undefined;
  mocks.metrics = undefined;
  mocks.dlqSummary = undefined;
  mocks.invocations = undefined;
  mocks.sources = undefined;
  mocks.sourcesReadFor = [];
  mocks.chartSeries = [];
  mocks.debugProps = undefined;
  mocks.navigate.mockClear();
  mocks.connectorOptions = undefined;
  mocks.retry.mockClear();
  mocks.live = null;
});

const series = (metric: string, overview: boolean) => ({
  metric,
  label: metric,
  unit: 'Count',
  overview,
  datapoints: [{ t: '2026-11-04T20:00:00Z', v: 1 }],
});

describe('connector detail — an S3 connector', () => {
  it('shows what it connects to, labelled by its declaration', () => {
    renderPage(s3Connector());

    const identity = screen.getByTestId('connector-identity');
    expect(row(identity, 'bucketName')).toBe('Bucketprod-media-bucket');
    expect(row(identity, 'bucketRegion')).toBe('Regionus-east-1');
    expect(row(identity, 'uploadPermission')).toBe('UploadsRead and write');
    // Mutable settings are not its identity.
    expect(row(identity, 'dedupStrategy')).toBeNull();
  });

  it('offers browse, sync and upload actions because it declares them', () => {
    renderPage(s3Connector());

    expect(
      screen.getByRole('button', { name: 'CONNECTORS.DETAIL.TEST_CONNECTIVITY' })
    ).toBeTruthy();
    expect(screen.getByRole('button', { name: 'CONNECTORS.DETAIL.SYNC_NOW' })).toBeTruthy();
    expect(screen.getByRole('tab', { name: /CONNECTORS\.DETAIL\.TAB_EXPLORER/ })).toBeTruthy();
    expect(screen.getByRole('tab', { name: /CONNECTORS\.DETAIL\.TAB_SYNC_HISTORY/ })).toBeTruthy();
    expect(screen.getByText('CONNECTORS.DETAIL.UPLOAD_ENABLED')).toBeTruthy();
    expect(screen.getByRole('button', { name: 'CONNECTORS.DETAIL.DELETE_CONNECTOR' })).toBeTruthy();
    expect(mocks.syncHistoryIds).toContain('conn-1');
  });

  it('lists every declared setting on Configuration, empty ones as not set', () => {
    renderPage(s3Connector(), { tab: 'configuration' });

    const table = screen.getByTestId('connector-settings-table');
    expect(row(table, 'bucketName')).toBe('Bucketprod-media-bucket');
    expect(row(table, 'dedupStrategy')).toBe('Duplicate handlingLink and send for review');
    expect(row(table, 'maxConcurrency')).toBe('Maximum concurrency10');
    expect(row(table, 'prefixFilter.include')).toBe('Includemedia/');
    expect(row(table, 'prefixFilter.exclude')).toBe('Excludemedia/tmp/');
    expect(row(table, 'prefix')).toBe('PrefixCONNECTORS.SETTINGS.NOT_SET');
    expect(row(table, 'fullSyncSchedule')).toBe('Full sync scheduleCONNECTORS.SETTINGS.NOT_SET');
  });

  it('opens the explorer tab it asks for', () => {
    renderPage(s3Connector(), { tab: 'explorer' });

    expect(screen.getByTestId('explorer')).toBeInTheDocument();
  });
});

describe('connector detail — a connector of another type', () => {
  it('shows its store and endpoint as what it connects to', () => {
    renderPage(feedConnector());

    const identity = screen.getByTestId('connector-identity');
    expect(row(identity, 'integrationId')).toBe('Storeint-feed');
    expect(row(identity, 'endpoint')).toBe(`Endpoint${FEED_ENDPOINT}`);
    expect(row(identity, 'pollSeconds')).toBeNull();
  });

  it('offers no browse, sync or upload action it does not declare', () => {
    renderPage(feedConnector());

    expect(
      screen.queryByRole('button', { name: 'CONNECTORS.DETAIL.TEST_CONNECTIVITY' })
    ).toBeNull();
    expect(screen.queryByRole('button', { name: 'CONNECTORS.DETAIL.SYNC_NOW' })).toBeNull();
    expect(screen.queryByRole('tab', { name: /CONNECTORS\.DETAIL\.TAB_EXPLORER/ })).toBeNull();
    expect(screen.queryByRole('tab', { name: /CONNECTORS\.DETAIL\.TAB_SYNC_HISTORY/ })).toBeNull();
    expect(screen.queryByText('CONNECTORS.DETAIL.UPLOAD_ENABLED')).toBeNull();
    expect(screen.queryByText('CONNECTORS.DETAIL.READ_ONLY')).toBeNull();
    // Its sync history is not even read.
    expect(mocks.syncHistoryIds.every((id) => id === '')).toBe(true);
    // Pause and resume, upgrade and delete are the platform's, for every connector.
    expect(screen.getByRole('button', { name: 'CONNECTORS.DETAIL.PAUSE_CONNECTOR' })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'CONNECTORS.DETAIL.DELETE_CONNECTOR' })).toBeTruthy();
  });

  it('reads a tab it has no capability for as the overview', () => {
    renderPage(feedConnector(), { tab: 'explorer' });

    expect(screen.queryByTestId('explorer')).toBeNull();
    expect(screen.getByRole('tab', { name: /CONNECTORS\.DETAIL\.TAB_OVERVIEW/ })).toHaveAttribute(
      'aria-selected',
      'true'
    );
  });

  it('lists its settings on Configuration from its own declaration', () => {
    renderPage(feedConnector(), { tab: 'configuration' });

    const table = screen.getByTestId('connector-settings-table');
    expect(row(table, 'endpoint')).toBe(`Endpoint${FEED_ENDPOINT}`);
    expect(row(table, 'pollSeconds')).toBe('Poll interval (seconds)60');
    expect(row(table, 'bucketName')).toBeNull();
  });
});

describe('connector detail — ownership', () => {
  it('never offers to delete a connector Media Lake manages', () => {
    renderPage(s3Connector({ ownership: 'managed' }), { tab: 'configuration' });

    expect(screen.queryByRole('button', { name: 'CONNECTORS.DETAIL.DELETE_CONNECTOR' })).toBeNull();
    expect(screen.getByText('CONNECTORS.DETAIL.OWNERSHIP_MANAGED')).toBeInTheDocument();
  });
});

describe('connector detail — a connector that watches sources', () => {
  it('offers a Sources tab and opens it when asked', () => {
    renderPage(tamsConnector(), { tab: 'sources' });

    expect(screen.getByRole('tab', { name: /CONNECTORS\.DETAIL\.TAB_SOURCES/ })).toHaveAttribute(
      'aria-selected',
      'true'
    );
    expect(screen.getByTestId('sources-section')).toHaveAttribute('data-connector-id', 'conn-1');
  });

  it('offers none of the S3-only actions it does not declare', () => {
    renderPage(tamsConnector());

    expect(
      screen.queryByRole('button', { name: 'CONNECTORS.DETAIL.TEST_CONNECTIVITY' })
    ).toBeNull();
    expect(screen.queryByRole('button', { name: 'CONNECTORS.DETAIL.SYNC_NOW' })).toBeNull();
    expect(screen.queryByRole('tab', { name: /CONNECTORS\.DETAIL\.TAB_EXPLORER/ })).toBeNull();
    expect(screen.queryByRole('tab', { name: /CONNECTORS\.DETAIL\.TAB_SYNC_HISTORY/ })).toBeNull();
    expect(screen.queryByText('CONNECTORS.DETAIL.UPLOAD_ENABLED')).toBeNull();
    // What it connects to: its store.
    const identity = screen.getByTestId('connector-identity');
    expect(row(identity, 'integrationId')).toBe('Storeint-tams');
  });

  it('has no Sources tab on a connector that does not declare sources', () => {
    renderPage(s3Connector(), { tab: 'sources' });

    expect(screen.queryByRole('tab', { name: /CONNECTORS\.DETAIL\.TAB_SOURCES/ })).toBeNull();
    expect(screen.queryByTestId('sources-section')).toBeNull();
    expect(screen.getByRole('tab', { name: /CONNECTORS\.DETAIL\.TAB_OVERVIEW/ })).toHaveAttribute(
      'aria-selected',
      'true'
    );
  });
});

describe('connector detail — stats only for what the connector has', () => {
  it('shows a queue-fed connector its queue, DLQ and Human Review numbers', () => {
    mocks.dlqSummary = {
      sqsDlqDepth: 2,
      lambdaDlqDepth: 1,
      humanReviewPending: 3,
      last24hFailed: 4,
    };
    renderPage(s3Connector());

    expect(screen.getByTestId('connector-sqs-dlq')).toHaveTextContent('2');
    expect(screen.getByTestId('connector-lambda-dlq')).toHaveTextContent('1');
    expect(screen.getByTestId('connector-human-review')).toHaveTextContent('3');
    expect(screen.getByTestId('connector-last-24h-failed')).toHaveTextContent('4');
    expect(screen.getByRole('button', { name: 'CONNECTORS.DETAIL.QUEUE_DLQ' })).toBeTruthy();
    expect(screen.queryByTestId('connector-sources-watched')).toBeNull();
    // It reads no sources.
    expect(mocks.sourcesReadFor.every((id) => id === undefined)).toBe(true);
  });

  it('shows a source connector its sources instead of queue cards', () => {
    mocks.dlqSummary = {
      sqsDlqDepth: 0,
      lambdaDlqDepth: 0,
      humanReviewPending: 0,
      last24hFailed: 6,
    };
    mocks.sources = [
      { sourceRef: 'a', liveness: 'live' },
      { sourceRef: 'b', liveness: 'stalled', error: { code: 'STORE_UNAVAILABLE', message: 'm' } },
      { sourceRef: 'c', liveness: 'complete' },
    ];
    renderPage(tamsConnector());

    expect(screen.getByTestId('connector-sources-watched')).toHaveTextContent('3');
    // Watching sources is normal: the count is not drawn as a warning, unlike Stalled.
    const watchedValue = within(screen.getByTestId('connector-sources-watched')).getByText('3');
    expect(watchedValue).toHaveClass('text-text');
    expect(watchedValue).not.toHaveClass('text-status-warning-text');
    const stalledValue = within(screen.getByTestId('connector-sources-stalled')).getByText('1');
    expect(stalledValue).toHaveClass('text-status-warning-text');
    expect(screen.getByTestId('connector-sources-stalled')).toHaveTextContent('1');
    expect(screen.getByTestId('connector-sources-failing')).toHaveTextContent('1');
    expect(screen.getByTestId('connector-last-24h-failed')).toHaveTextContent('6');
    expect(screen.queryByTestId('connector-sqs-dlq')).toBeNull();
    expect(screen.queryByTestId('connector-lambda-dlq')).toBeNull();
    expect(screen.queryByTestId('connector-human-review')).toBeNull();
    // The quick stat is its sources, live / failing, not a queue it does not have.
    expect(screen.queryByRole('button', { name: 'CONNECTORS.DETAIL.QUEUE_DLQ' })).toBeNull();
    expect(screen.getByTestId('connector-quick-sources')).toHaveTextContent('1 / 1');
  });

  it("shows a source connector's lag, failure streak, cuts and analysis windows", () => {
    mocks.sources = [
      { sourceRef: 'a', liveness: 'live', headLagSeconds: 4.7, failureCount: 0 },
      { sourceRef: 'b', liveness: 'live', headLagSeconds: 61, failureCount: 2 },
    ];
    mocks.metrics = {
      series: [
        {
          ...series('derivedAssets', false),
          datapoints: [
            { t: 'a', v: 2 },
            { t: 'b', v: 1 },
          ],
        },
        series('windowsAnnounced', false),
      ],
    };
    renderPage(tamsConnector());

    expect(screen.getByTestId('connector-sources-live')).toHaveTextContent('2');
    expect(screen.getByTestId('connector-sources-head-lag')).toHaveTextContent(
      'CONNECTORS.SOURCES.DURATION.MINUTES:{"value":"1"}'
    );
    expect(screen.getByTestId('connector-sources-failures-in-a-row')).toHaveTextContent('2');
    expect(screen.getByTestId('connector-derived-assets')).toHaveTextContent('3');
    expect(screen.getByTestId('connector-windows-announced')).toHaveTextContent('1');
  });

  it("shows how a connector's derived asset sources are going", () => {
    mocks.sources = [{ sourceRef: 'a', liveness: 'live' }];
    mocks.metrics = {
      series: [
        { ...series('cutsWritten', false), datapoints: [{ t: 'a', v: 2 }] },
        {
          ...series('cutSegments', false),
          datapoints: [
            { t: 'a', v: 600 },
            { t: 'b', v: 12 },
          ],
        },
        { ...series('cutWriteFailures', false), datapoints: [{ t: 'b', v: 1 }] },
        series('cutsDeleted', false),
      ],
    };
    renderPage(tamsConnector());

    expect(screen.getByTestId('connector-cuts-written')).toHaveTextContent('2');
    expect(screen.getByTestId('connector-cut-segments')).toHaveTextContent('612');
    expect(screen.getByTestId('connector-cut-write-failures')).toHaveTextContent('1');
    expect(screen.getByTestId('connector-cuts-deleted')).toHaveTextContent('1');
  });

  it('leaves out a stat the backend does not serve', () => {
    // A 2.1.0 worker records no lag or failure streak, and reports no metrics.
    mocks.sources = [{ sourceRef: 'a', liveness: 'live' }];
    mocks.metrics = { series: [series('invocations', true)] };
    renderPage(tamsConnector());

    expect(screen.getByTestId('connector-sources-watched')).toHaveTextContent('1');
    expect(screen.queryByTestId('connector-sources-head-lag')).toBeNull();
    expect(screen.queryByTestId('connector-sources-failures-in-a-row')).toBeNull();
    expect(screen.queryByTestId('connector-derived-assets')).toBeNull();
    expect(screen.queryByTestId('connector-windows-announced')).toBeNull();
    expect(screen.queryByTestId('connector-cuts-written')).toBeNull();
    expect(screen.queryByTestId('connector-cut-write-failures')).toBeNull();
  });

  it('charts only the series the backend flags for the overview', () => {
    mocks.metrics = { series: [series('invocations', true), series('errors', false)] };
    renderPage(tamsConnector());

    expect(mocks.chartSeries.map((s) => (s as { id: string }).id)).toEqual(['invocations']);
  });

  it('scores the health chip from /health', () => {
    mocks.health = { band: 'degraded', issues: [] };
    mocks.dlqSummary = { band: 'healthy' };
    renderPage(tamsConnector());

    expect(screen.getByText('common:HEALTH.BAND.DEGRADED')).toBeInTheDocument();
  });

  it("opens Sources from a source connector's recent failure", () => {
    mocks.invocations = {
      invocations: [{ objectKey: 'source-1', timestamp: 't', errorCode: 'STORE_UNAVAILABLE' }],
    };
    renderPage(tamsConnector());

    screen.getByTestId('connector-recent-failures').querySelector('button')?.click();

    expect(mocks.navigate).toHaveBeenCalledWith(
      expect.objectContaining({ search: expect.objectContaining({ tab: 'sources' }) })
    );
  });

  it('offers the object trace only with browse, and the breaker only once recorded', () => {
    renderPage(tamsConnector(), { tab: 'debug' });
    expect(mocks.debugProps).toMatchObject({ canTrace: false, hasBreaker: false });

    cleanup();
    renderPage(s3Connector({ hasBreaker: true }), { tab: 'debug' });
    expect(mocks.debugProps).toMatchObject({ canTrace: true, hasBreaker: true });
  });
});

describe('connector detail — a Box connector has its own page', () => {
  const boxConnector = () =>
    s3Connector({
      connectorId: 'conn-box',
      connectorType: 'box',
      config: { integrationId: 'int-box' },
      capabilities: ['poll', 'browse', 'sources', 'sync', 'cleanup', 'stats'],
      hasQueue: false,
      deployedVersion: 'box#2.0.0',
      landingBucket: { name: 'ml-landing-box', region: 'us-east-1' },
      sourceStorage: { provider: 'box' },
      declaration: {
        ...s3Connector().declaration,
        landingBucket: { ingest: { connector: 'box', version: '2.0.0' } },
        sourceStorage: { provider: 'box' },
      },
    });

  it("shows the shared copies overview and Box's own sections instead of the generic cards", () => {
    renderPage(boxConnector());

    expect(screen.getByTestId('copies-overview')).toBeInTheDocument();
    expect(screen.getByTestId('box-overview')).toBeInTheDocument();
    expect(screen.queryByTestId('connector-sources-watched')).toBeNull();
    expect(screen.queryByTestId('connector-last-24h-failed')).toBeNull();
  });

  it('shows the shared copies overview for a landing type that has no page of its own, beside the generic cards', () => {
    renderPage(
      s3Connector({
        connectorType: 'made-up-landing',
        landingBucket: { name: 'ml-landing-1' },
        declaration: {
          ...s3Connector().declaration,
          landingBucket: { ingest: { connector: 'made-up-landing', version: '1.0.0' } },
        },
      })
    );

    expect(screen.getByTestId('copies-overview')).toBeInTheDocument();
    expect(screen.queryByTestId('box-overview')).toBeNull();
    expect(screen.getByTestId('connector-last-24h-failed')).toBeInTheDocument();
  });

  it('shows no copies overview for a connector whose declaration has no landing bucket', () => {
    renderPage(s3Connector());
    expect(screen.queryByTestId('copies-overview')).toBeNull();
    cleanup();

    renderPage(tamsConnector());
    expect(screen.queryByTestId('copies-overview')).toBeNull();
  });

  it('words its Sources tab as watched folders', () => {
    renderPage(boxConnector());

    expect(screen.getByRole('tab', { name: /CONNECTORS\.BOX\.SOURCES\.TAB/ })).toBeInTheDocument();
    expect(screen.queryByRole('tab', { name: /CONNECTORS\.DETAIL\.TAB_SOURCES/ })).toBeNull();
  });

  it('leaves S3 and TAMS with the generic overview and Sources wording', () => {
    renderPage(s3Connector());
    expect(screen.queryByTestId('box-overview')).toBeNull();
    expect(screen.getByTestId('connector-last-24h-failed')).toBeInTheDocument();
    cleanup();

    renderPage(tamsConnector());
    expect(screen.queryByTestId('box-overview')).toBeNull();
    expect(screen.getByTestId('connector-sources-watched')).toBeInTheDocument();
    expect(
      screen.getByRole('tab', { name: /CONNECTORS\.DETAIL\.TAB_SOURCES/ })
    ).toBeInTheDocument();
  });
});

describe('connector detail — Box wording of the quick stat', () => {
  const box = () =>
    s3Connector({
      connectorId: 'conn-box',
      connectorType: 'box',
      capabilities: ['poll', 'browse', 'sources', 'sync', 'cleanup', 'stats'],
      hasQueue: false,
    });

  it('says folders for a Box connector and sources for S3 and TAMS', () => {
    renderPage(box());
    expect(screen.getByRole('button', { name: 'CONNECTORS.BOX.SOURCES.QUICK_STAT' })).toBeVisible();
    expect(screen.queryByText('CONNECTORS.DETAIL.SOURCES_LIVE_FAILING')).toBeNull();
    cleanup();

    renderPage(tamsConnector());
    expect(
      screen.getByRole('button', { name: 'CONNECTORS.DETAIL.SOURCES_LIVE_FAILING' })
    ).toBeVisible();
  });
});

describe('connector detail — the Box quick stat counts watched folders', () => {
  it('counts every watched folder, since a Box folder is never live', () => {
    mocks.sources = [
      { sourceRef: '0', liveness: 'complete' },
      { sourceRef: '123', liveness: 'complete', error: { code: 'BOX_ERROR', message: 'm' } },
    ];
    renderPage(
      s3Connector({
        connectorId: 'conn-box',
        connectorType: 'box',
        capabilities: ['poll', 'browse', 'sources', 'sync', 'cleanup', 'stats'],
        hasQueue: false,
      })
    );

    expect(screen.getByTestId('connector-quick-sources')).toHaveTextContent('2 / 1');
  });
});

describe('connector detail — a connector being created', () => {
  const provisioning = (over: Record<string, unknown> = {}) =>
    s3Connector({
      status: 'provisioning',
      capabilities: [],
      provisioning: { state: 'running', step: 3, totalSteps: 9, stepKey: 'worker_role', ...over },
    });

  it('shows the progress panel instead of the stats, tabs and actions', () => {
    renderPage(provisioning());

    expect(screen.getByTestId('connector-provisioning')).toBeInTheDocument();
    expect(screen.queryByTestId('connector-identity')).toBeNull();
    expect(screen.queryByRole('tab')).toBeNull();
    expect(screen.queryByRole('button', { name: 'CONNECTORS.DETAIL.SYNC_NOW' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'common:ACTIONS.EDIT' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'CONNECTORS.DETAIL.PAUSE_CONNECTOR' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'CONNECTORS.DETAIL.DELETE_CONNECTOR' })).toBeNull();
  });

  it('polls the connector every 3 s while provisioning and the socket is not live', () => {
    renderPage(provisioning());
    const interval = mocks.connectorOptions?.refetchInterval as (q: unknown) => unknown;
    const query = (status: string) => ({ state: { data: { status } } });

    expect(interval(query('provisioning'))).toBe(3000);
    // The run ended: the poll stops.
    expect(interval(query('active'))).toBe(false);
    expect(interval(query('error'))).toBe(false);
  });

  it('does not poll while the socket delivers', () => {
    mocks.live = { isLive: true };
    renderPage(provisioning());
    const interval = mocks.connectorOptions?.refetchInterval as (q: unknown) => unknown;
    expect(interval({ state: { data: { status: 'provisioning' } } })).toBe(false);
  });

  it('gives way to the normal page once the connector is active', () => {
    renderPage(s3Connector({ provisioning: { state: 'succeeded', step: 9, totalSteps: 9 } }));

    expect(screen.queryByTestId('connector-provisioning')).toBeNull();
    expect(screen.getByTestId('connector-identity')).toBeInTheDocument();
    expect(screen.getAllByRole('tab').length).toBeGreaterThan(0);
  });

  it('keeps the panel for a failed creation and retries it', () => {
    renderPage(
      s3Connector({
        status: 'error',
        provisioning: {
          state: 'failed',
          step: 4,
          totalSteps: 9,
          stepKey: 'queue_worker_role',
          error: { code: 'ROLE_FAILED', message: 'The role could not be created' },
        },
      })
    );

    expect(screen.getByTestId('provisioning-error')).toHaveTextContent('ROLE_FAILED');
    fireEvent.click(screen.getByTestId('provisioning-retry'));
    expect(mocks.retry).toHaveBeenCalledWith('conn-1', expect.any(Object));
    expect(screen.getByTestId('provisioning-delete')).toBeInTheDocument();
  });
});
