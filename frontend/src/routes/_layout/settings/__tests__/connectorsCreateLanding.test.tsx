/**
 * After creating a connector that watches sources, the reader lands on its Sources tab
 * — such a connector does nothing until it is given sources. Any other connector opens
 * on its page too (the create is accepted, not finished: the page shows the setup
 * progress). Decided by the created connector's capabilities, never its type.
 */

import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import type { ReactNode } from 'react';
import type { CreateConnectorInput } from '@/features/connectors/types';
import { s3Connector, tamsConnector } from '@/features/connectors/__tests__/catalogFixtures';

const mocks = vi.hoisted(() => ({
  navigate: vi.fn(),
  mutateAsync: vi.fn(),
  closeCreateModal: vi.fn(),
}));

vi.mock('@tanstack/react-router', () => ({
  createFileRoute: () => (config: Record<string, unknown>) => config,
  useNavigate: () => mocks.navigate,
}));

vi.mock('@/i18n', () => ({ useI18n: () => ({ t: (key: string) => key }) }));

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
  useConnectors: () => ({ data: [], isLoading: false, error: null }),
  useCreateConnector: () => ({ mutateAsync: mocks.mutateAsync, isPending: false }),
  useUpdateConnector: () => mutation,
  useTriggerSync: () => mutation,
  useEnableConnector: () => mutation,
  useDisableConnector: () => mutation,
  useUpgradableConnectorIds: () => new Set<string>(),
}));

vi.mock('@/features/connectors/store', () => ({
  useIsCreateModalOpen: () => true,
  useConnectorActions: () => ({
    openCreateModal: vi.fn(),
    closeCreateModal: mocks.closeCreateModal,
  }),
}));

vi.mock('@/features/connectors/hooks/useFleetHealth', () => ({
  fleetSortRank: () => 0,
  useFleetHealth: () => ({ statusById: {}, counts: { healthy: 0, degraded: 0, error: 0 } }),
}));

// The wizard has its own suite: here it creates whatever the test hands it.
const pending = vi.hoisted(() => ({ input: undefined as unknown }));
vi.mock('@/features/connectors/components/ConnectorModal', () => ({
  ConnectorModal: ({ onCreate }: { onCreate: (input: CreateConnectorInput) => Promise<void> }) => (
    <button type="button" onClick={() => void onCreate(pending.input as CreateConnectorInput)}>
      create-it
    </button>
  ),
}));
vi.mock('@/features/connectors/components/ConnectorsDashboard', () => ({
  ConnectorsDashboard: () => null,
}));
vi.mock('@/features/connectors/components/ConnectorLiveBadge', () => ({
  ConnectorLiveBadge: () => null,
}));
vi.mock('@/features/connectors/components/ConnectorsFilterBar', () => ({
  ConnectorsFilterBar: () => null,
}));
vi.mock('@/features/connectors/components/StorageConnectorCard', () => ({
  StorageConnectorCard: () => null,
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

import { Route } from '../connectors.index';

const Page = (Route as unknown as { component: () => React.ReactElement }).component;

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

describe('after creating a connector', () => {
  it('lands on the Sources tab of a connector that watches sources', async () => {
    const user = userEvent.setup();
    pending.input = {
      name: 'Studio store',
      connectorType: 'tams',
      config: { integrationId: 'int-tams', completeAfterSeconds: 3600 },
    };
    mocks.mutateAsync.mockResolvedValue(tamsConnector());
    render(<Page />);

    await user.click(screen.getByText('create-it'));

    await waitFor(() =>
      expect(mocks.navigate).toHaveBeenCalledWith({
        to: '/settings/connectors/$connectorId',
        params: { connectorId: 'conn-tams' },
        search: { tab: 'sources' },
      })
    );
    expect(mocks.mutateAsync).toHaveBeenCalledWith(pending.input);
    expect(mocks.closeCreateModal).toHaveBeenCalled();
  });

  it('opens the page of a connector that does not, on its default tab', async () => {
    const user = userEvent.setup();
    pending.input = { name: 'Media', connectorType: 's3', config: { bucketName: 'media' } };
    mocks.mutateAsync.mockResolvedValue(s3Connector());
    render(<Page />);

    await user.click(screen.getByText('create-it'));

    await waitFor(() => expect(mocks.closeCreateModal).toHaveBeenCalled());
    expect(mocks.navigate).toHaveBeenCalledWith({
      to: '/settings/connectors/$connectorId',
      params: { connectorId: s3Connector().connectorId },
    });
  });
});
