/**
 * A connector waiting for its setup in the connectors list: it needs a person to act, so
 * the "needs attention" filter and count take it. It is not healthy and not an alert, so
 * the healthy filter and the critical count leave it out, and the fleet rollup counts it
 * beside the bands, not in them.
 */

import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import type { ReactNode } from 'react';
import type { Connector } from '@/features/connectors/types';
import { listRow, s3Connector } from '@/features/connectors/__tests__/catalogFixtures';
import type { ConnectorFilterKey } from '@/features/connectors/components/ConnectorsFilterBar';

const mocks = vi.hoisted(() => ({ connectors: [] as unknown[] }));

vi.mock('@tanstack/react-router', () => ({
  createFileRoute: () => (config: Record<string, unknown>) => config,
  useNavigate: () => vi.fn(),
}));
vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, values?: Record<string, unknown>) =>
      values ? `${key}:${JSON.stringify(values)}` : key,
  }),
}));
vi.mock('framer-motion', () => ({
  motion: { div: ({ children }: { children: ReactNode }) => <div>{children}</div> },
}));
vi.mock('@/utils/logger', () => ({
  logger: { info: vi.fn(), debug: vi.fn(), warn: vi.fn(), error: vi.fn() },
}));
vi.mock('@/authorization', () => ({
  PermissionGate: ({ children }: { children: ReactNode }) => <>{children}</>,
}));
vi.mock('@/shared/components/ui/primitives', async (importOriginal) => ({
  ...(await importOriginal<Record<string, unknown>>()),
  toast: { success: vi.fn(), error: vi.fn() },
}));

const mutation = { mutate: vi.fn(), mutateAsync: vi.fn(), isPending: false };
vi.mock('@/features/connectors/api', () => ({
  useConnectors: () => ({ data: mocks.connectors, isLoading: false, error: null }),
  useCreateConnector: () => mutation,
  useUpdateConnector: () => mutation,
  useTriggerSync: () => mutation,
  useEnableConnector: () => mutation,
  useDisableConnector: () => mutation,
  useUpgradableConnectorIds: () => new Set<string>(),
}));
vi.mock('@/features/connectors/store', () => ({
  useIsCreateModalOpen: () => false,
  useConnectorActions: () => ({ openCreateModal: vi.fn(), closeCreateModal: vi.fn() }),
}));
vi.mock('@/features/connectors/components/ConnectorModal', () => ({ ConnectorModal: () => null }));
vi.mock('@/features/connectors/components/ConnectorsDashboard', () => ({
  ConnectorsDashboard: () => null,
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
vi.mock('@/features/connectors/components/ConnectorEditModal', () => ({
  ConnectorEditModal: () => null,
}));
vi.mock('@/features/connectors/components/ConnectorsFilterBar', () => ({
  ConnectorsFilterBar: ({
    counts,
    onFilterChange,
  }: {
    counts: Record<string, number>;
    onFilterChange: (key: ConnectorFilterKey) => void;
  }) => (
    <div>
      {(['all', 'healthy', 'attention'] as const).map((key) => (
        <button
          key={key}
          type="button"
          data-testid={`filter-${key}`}
          onClick={() => onFilterChange(key)}
        >
          {key}:{counts[key]}
        </button>
      ))}
    </div>
  ),
}));
vi.mock('@/features/connectors/components/StorageConnectorCard', () => ({
  StorageConnectorCard: ({ connector }: { connector: Connector }) => (
    <div data-testid="card" data-id={connector.connectorId} />
  ),
}));

import { Route } from '../connectors.index';

const Page = (Route as unknown as { component: () => React.ReactElement }).component;

const row = (connectorId: string, status: Connector['status']): Connector => ({
  ...listRow(s3Connector()),
  connectorId,
  status,
});

const showing = () => screen.queryAllByTestId('card').map((c) => c.getAttribute('data-id'));

afterEach(() => {
  cleanup();
  mocks.connectors = [];
});

describe('the connectors list with a connector waiting for setup', () => {
  const setup = () => {
    mocks.connectors = [
      row('good', 'active'),
      row('waiting', 'awaiting_setup'),
      row('broken', 'error'),
    ];
    return render(<Page />);
  };

  it('counts it under needs attention and shows it in that filter', () => {
    setup();
    expect(screen.getByTestId('filter-attention')).toHaveTextContent('attention:2');

    fireEvent.click(screen.getByTestId('filter-attention'));
    expect(showing()).toEqual(expect.arrayContaining(['waiting', 'broken']));
    expect(showing()).not.toContain('good');
  });

  it('keeps it out of the healthy filter', () => {
    setup();
    expect(screen.getByTestId('filter-healthy')).toHaveTextContent('healthy:1');
    fireEvent.click(screen.getByTestId('filter-healthy'));
    expect(showing()).toEqual(['good']);
  });

  it('counts it beside the fleet bands, not in them', () => {
    setup();
    expect(screen.getByTestId('health-rollup-awaiting-setup')).toHaveTextContent('{"count":1}');
    expect(screen.getByText('CONNECTORS.HEALTH_ROLLUP.HEALTHY:{"count":1}')).toBeInTheDocument();
    expect(screen.getByText('CONNECTORS.HEALTH_ROLLUP.ERROR:{"count":1}')).toBeInTheDocument();
  });

  it('shows no waiting count when none waits', () => {
    mocks.connectors = [row('good', 'active')];
    render(<Page />);
    expect(screen.queryByTestId('health-rollup-awaiting-setup')).toBeNull();
  });
});
