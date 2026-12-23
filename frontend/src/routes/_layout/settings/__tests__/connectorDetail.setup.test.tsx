/**
 * The connector detail page around setup and the first copy, for a made-up type that
 * declares `setup` and a landing bucket. The page follows the connector's status and the
 * fields the API serves, never a type name:
 *
 *  - `awaiting_setup`: the setup panel shows, and pause, resume and Sync now are not offered;
 *  - active with a landing bucket and no first copy: the count panel shows;
 *  - after the first copy has started: the count panel is gone and Sync now is offered;
 *  - "Setup details" opens the setup panel again on an active connector of a `setup` type.
 */

import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import type { ReactNode } from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { ConnectorDetail } from '@/features/connectors/types';
import { feedConnector } from '@/features/connectors/__tests__/catalogFixtures';

const mocks = vi.hoisted(() => ({
  connector: undefined as unknown,
  triggerMutate: vi.fn(),
}));

vi.mock('@tanstack/react-router', () => ({
  createFileRoute: () => (config: Record<string, unknown>) => ({
    ...config,
    useParams: () => ({ connectorId: 'conn-1' }),
    useSearch: () => ({}),
  }),
  useNavigate: () => vi.fn(),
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
vi.mock('@/features/uploads', () => ({
  UploadAccessControl: () => null,
  ConnectorAliasesAccess: () => null,
}));
vi.mock('@/shared/components/charts', () => ({ TimeSeriesChart: () => null }));

const mutation = { mutate: vi.fn(), mutateAsync: vi.fn(), isPending: false };
vi.mock('@/features/connectors/api', () => ({
  useConnector: () => ({ data: mocks.connector, isLoading: false, error: null }),
  useProvisionConnector: () => mutation,
  useActiveSyncJob: () => undefined,
  useSyncHistory: () => ({ data: [] }),
  useConnectorVersionStatus: () => ({ data: undefined }),
  useConnectorHealth: () => ({ data: undefined }),
  useConnectorMetrics: () => ({ data: undefined }),
  useInvocations: () => ({ data: undefined }),
  useDlqSummary: () => ({ data: undefined }),
  useTriggerSync: () => ({ ...mutation, mutate: mocks.triggerMutate }),
  useTestConnectivity: () => mutation,
  useRollbackConnector: () => mutation,
  useUpdateConnector: () => mutation,
}));
vi.mock('@/features/connectors/hooks/useConnectorQueueLive', () => ({
  useConnectorLive: () => null,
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
  ConnectorExplorer: () => null,
  objectStorageUri: (_c: unknown, key: string) => key,
}));
vi.mock('@/features/connectors/api/sources', () => ({
  useConnectorSources: () => ({ data: undefined }),
}));
vi.mock('@/features/connectors/components/debug', () => ({ DebugConsole: () => null }));
vi.mock('@/features/connectors/components/sources', () => ({
  ConnectorSourcesSection: () => null,
}));
vi.mock('@/features/connectors/components/box/BoxOverview', () => ({ BoxOverview: () => null }));
vi.mock('@/features/connectors/components/CopiesOverview', () => ({
  CopiesOverview: () => <div data-testid="copies-overview" />,
}));
vi.mock('@/features/connectors/components/ConnectorSetupPanel', () => ({
  ConnectorSetupPanel: ({ connector }: { connector: { status: string } }) => (
    <div data-testid="connector-setup-panel" data-status={connector.status} />
  ),
}));
vi.mock('@/features/connectors/components/ConnectorCountPanel', () => ({
  ConnectorCountPanel: () => <div data-testid="connector-count-panel" />,
}));

import { Route } from '../connectors.$connectorId';

const Page = (Route as unknown as { component: () => React.ReactElement }).component;

/** A made-up type that declares `setup` and a landing bucket, and copies by its own worker. */
function landingConnector(overrides: Partial<ConnectorDetail> = {}): ConnectorDetail {
  const base = feedConnector();
  return {
    ...base,
    connectorType: 'made-up-landing',
    capabilities: ['sync', 'poll'],
    landingBucket: { name: 'ml-landing-1', region: 'us-east-1' },
    sourceStorage: { provider: 'made-up', bucket: 'src' },
    firstCopyStartedAt: null,
    declaration: {
      ...base.declaration,
      capabilities: ['sync', 'poll'],
      setup: { kind: 'git', path: 'customer/', values: [], secrets: [], outputs: [] },
    },
    ...overrides,
  };
}

function renderPage(connector: ConnectorDetail) {
  mocks.connector = connector;
  return render(<Page />);
}

afterEach(() => {
  cleanup();
  mocks.connector = undefined;
  mocks.triggerMutate.mockClear();
});

describe('a connector waiting for its setup', () => {
  it('shows the setup panel and the "Waiting for setup" status', () => {
    renderPage(landingConnector({ status: 'awaiting_setup', landingBucket: undefined }));

    expect(screen.getByTestId('connector-setup-panel')).toHaveAttribute(
      'data-status',
      'awaiting_setup'
    );
    expect(screen.getByText('CONNECTORS.DETAIL.STATUS_AWAITING_SETUP')).toBeInTheDocument();
  });

  it('offers no Sync now, no pause and no resume', () => {
    renderPage(landingConnector({ status: 'awaiting_setup' }));

    expect(screen.queryByRole('button', { name: 'CONNECTORS.DETAIL.SYNC_NOW' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'CONNECTORS.DETAIL.PAUSE_CONNECTOR' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'CONNECTORS.DETAIL.RESUME_CONNECTOR' })).toBeNull();
  });

  it('still offers edit and delete', () => {
    renderPage(landingConnector({ status: 'awaiting_setup' }));

    expect(screen.getByRole('button', { name: 'common:ACTIONS.EDIT' })).toBeInTheDocument();
    expect(
      screen.getByRole('button', { name: 'CONNECTORS.DETAIL.DELETE_CONNECTOR' })
    ).toBeInTheDocument();
  });

  it('does not show the count panel', () => {
    renderPage(landingConnector({ status: 'awaiting_setup' }));
    expect(screen.queryByTestId('connector-count-panel')).toBeNull();
  });

  it('does not offer "Setup details" while the setup panel is already open', () => {
    renderPage(landingConnector({ status: 'awaiting_setup' }));
    expect(screen.queryByTestId('setup-details-toggle')).toBeNull();
  });
});

describe('an active connector with a landing bucket', () => {
  it('shows the count panel before the first copy has started', () => {
    renderPage(landingConnector({ status: 'active' }));

    expect(screen.getByTestId('connector-count-panel')).toBeInTheDocument();
    expect(screen.queryByTestId('connector-setup-panel')).toBeNull();
  });

  it('drops the count panel once the first copy has started, and Sync now works', () => {
    renderPage(landingConnector({ status: 'active', firstCopyStartedAt: '2026-12-19T10:00:00Z' }));

    expect(screen.queryByTestId('connector-count-panel')).toBeNull();
    expect(screen.getByRole('button', { name: 'CONNECTORS.DETAIL.SYNC_NOW' })).toBeInTheDocument();
    expect(
      screen.getByRole('button', { name: 'CONNECTORS.DETAIL.PAUSE_CONNECTOR' })
    ).toBeInTheDocument();
  });

  it('Sync now sends mode copy', () => {
    renderPage(landingConnector({ status: 'active', firstCopyStartedAt: '2026-12-19T10:00:00Z' }));

    fireEvent.click(screen.getByRole('button', { name: 'CONNECTORS.DETAIL.SYNC_NOW' }));
    fireEvent.click(screen.getByTestId('confirm-connector-sync'));
    expect(mocks.triggerMutate.mock.calls[0][0]).toEqual({ connectorId: 'conn-1', mode: 'copy' });
  });

  it('opens the setup details again on request, and closes them', () => {
    renderPage(landingConnector({ status: 'active' }));

    fireEvent.click(screen.getByTestId('setup-details-toggle'));
    expect(screen.getByTestId('connector-setup-panel')).toHaveAttribute('data-status', 'active');
    fireEvent.click(screen.getByTestId('setup-details-toggle'));
    expect(screen.queryByTestId('connector-setup-panel')).toBeNull();
  });
});

describe('a connector without a landing bucket or a setup', () => {
  it('shows neither panel and no setup details', () => {
    renderPage(
      landingConnector({
        status: 'active',
        landingBucket: undefined,
        declaration: { ...feedConnector().declaration },
      })
    );

    expect(screen.queryByTestId('connector-count-panel')).toBeNull();
    expect(screen.queryByTestId('connector-setup-panel')).toBeNull();
    expect(screen.queryByTestId('setup-details-toggle')).toBeNull();
  });
});
