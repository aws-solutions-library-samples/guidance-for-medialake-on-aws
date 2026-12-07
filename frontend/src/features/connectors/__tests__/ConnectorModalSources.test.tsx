/**
 * The wizard's Sources step: shown only for a type
 * whose version declares `source_preview`, and only to a holder of `connectors:create`;
 * it previews the store through the integration the Settings step names.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { ReactNode } from 'react';
import { TAMS_ENTRY } from './catalogFixtures';

const get = vi.fn();
const rawGet = vi.fn();
vi.mock('@/shared/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/api')>();
  return {
    ...actual,
    api: {
      ...actual.api,
      get: (...args: unknown[]) => get(...args),
      raw: () => ({ get: (...args: unknown[]) => rawGet(...args) }),
    },
  };
});

let canCreate = true;
vi.mock('@/authorization', () => ({
  PermissionGate: ({ children, action }: { children: ReactNode; action: string }) =>
    action === 'create' && !canCreate ? null : <>{children}</>,
  usePermission: () => ({
    can: (action: string, subject: string) =>
      action === 'create' && subject === 'Connector' ? canCreate : true,
  }),
}));

vi.mock('@/features/integrations/api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/features/integrations/api')>()),
  useIntegration: () => ({ data: undefined }),
}));

const catalog = vi.fn();
vi.mock('../api', () => ({ useConnectorCatalog: () => catalog() }));

vi.mock('@/shared/components/integrations', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/shared/components/integrations')>()),
  IntegrationPickerField: ({ onSelect }: { onSelect: (id: string) => void }) => (
    <button type="button" onClick={() => onSelect('0b8f6a2e-1111-4222-8333-944445555666')}>
      select-store
    </button>
  ),
}));

vi.mock('@/shared/player', () => ({
  useOmakasePlayer: () => ({ containerRef: { current: null }, isLoading: false, error: null }),
}));
vi.mock('@byomakase/omakase-player/dist/omakase-player.css', () => ({}));

vi.mock('@tanstack/react-router', () => ({
  Link: ({ children }: { children: ReactNode }) => <a href="/">{children}</a>,
}));

vi.mock('framer-motion', () => ({
  AnimatePresence: ({ children }: { children: ReactNode }) => children,
  motion: {
    div: ({ children, ...props }: Record<string, unknown>) => {
      const rest = { ...props };
      for (const key of ['variants', 'initial', 'animate', 'exit', 'transition']) {
        delete rest[key];
      }
      return <div {...rest}>{children as ReactNode}</div>;
    },
  },
}));

import { ConnectorModal } from '../components/ConnectorModal';

const PREVIEWABLE = {
  ...TAMS_ENTRY,
  version: '1.0.0',
  capabilities: [...TAMS_ENTRY.capabilities, 'publish_events', 'source_preview'],
};

function renderWizard() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <ConnectorModal isOpen onClose={vi.fn()} onCreate={vi.fn()} />
    </QueryClientProvider>
  );
}

const stepLabels = () => screen.getByRole('progressbar').textContent ?? '';

beforeEach(() => {
  canCreate = true;
  // The package notice reads the installation: not installed.
  get.mockRejectedValue(new Error('not under test'));
  rawGet.mockResolvedValue({
    json: async () => [{ id: 'aedfa17e-0000-4000-8000-000000000001', label: 'Programme' }],
    headers: new Headers(),
  });
});
afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

describe('the Sources step', () => {
  it('is offered for a type declaring source_preview to a holder of connectors:create', () => {
    catalog.mockReturnValue({ data: [PREVIEWABLE], isLoading: false });
    renderWizard();
    expect(stepLabels()).toMatch(/Sources/);
  });

  it('is not offered without connectors:create', () => {
    canCreate = false;
    catalog.mockReturnValue({ data: [PREVIEWABLE], isLoading: false });
    renderWizard();
    expect(stepLabels()).not.toMatch(/Sources/);
  });

  it('is not offered for a type that does not declare source_preview', () => {
    catalog.mockReturnValue({ data: [TAMS_ENTRY], isLoading: false });
    renderWizard();
    expect(stepLabels()).not.toMatch(/Sources/);
  });

  it('lists the store of the integration the settings name', async () => {
    const user = userEvent.setup();
    catalog.mockReturnValue({ data: [PREVIEWABLE], isLoading: false });
    renderWizard();
    await user.click(screen.getByRole('button', { name: /Next/ }));
    await user.type(screen.getByTestId('connector-modal-name'), 'Store');
    await user.click(screen.getByText('select-store'));
    await user.click(screen.getByRole('button', { name: /Next/ }));
    expect(await screen.findByTestId('wizard-sources-step')).toBeInTheDocument();
    expect(await screen.findByTestId('wizard-source')).toHaveTextContent('Programme');
    expect(String(rawGet.mock.calls[0][0])).toBe(
      'media/tams/preview/0b8f6a2e-1111-4222-8333-944445555666/sources?limit=50'
    );
  });
});
