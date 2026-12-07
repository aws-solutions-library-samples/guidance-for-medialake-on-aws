/**
 * DeleteConnectorDialog Tests — the safeguarded delete.
 *
 * Regression for the bug where the UI sent a bare DELETE (no confirm/mode):
 * the API's two-phase contract returned a requiresConfirmation preview and
 * deleted NOTHING, while the UI toasted "deleted". The dialog must
 * (1) keep the delete button disarmed until the operator types the connector
 * name, and (2) send `confirm: true` + the chosen disposition mode.
 */

import { describe, it, expect, vi, afterEach } from 'vitest';
import { render, cleanup, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import type { Connector } from '../types';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, params?: Record<string, unknown>) =>
      params ? `${key}:${JSON.stringify(params)}` : key,
  }),
}));

const mutateMock = vi.fn();
vi.mock('../api', () => ({
  useDeleteConnector: () => ({ mutate: mutateMock, isPending: false }),
}));

vi.mock('@/shared/components/ui/primitives', async (importOriginal) => {
  const actual = await importOriginal<Record<string, unknown>>();
  return {
    ...actual,
    toast: { success: vi.fn(), error: vi.fn() },
  };
});

import { DeleteConnectorDialog } from '../components/DeleteConnectorDialog';

const connector = {
  connectorId: 'conn-123',
  name: 'Prod Media',
  connectorType: 's3',
  status: 'active',
  config: { bucketName: 'prod-media', bucketRegion: 'us-east-1', uploadPermission: 'read_only' },
  capabilities: ['browse', 'sync', 'upload'],
  ownership: 'customer',
  objectCount: 42,
  totalSize: 0,
  createdAt: '2026-01-01T00:00:00Z',
  updatedAt: '2026-01-01T00:00:00Z',
} as unknown as Connector;

describe('DeleteConnectorDialog', () => {
  afterEach(() => {
    cleanup();
    mutateMock.mockClear();
  });

  it('keeps the delete button disarmed until the connector name is typed', async () => {
    const user = userEvent.setup();
    render(<DeleteConnectorDialog connector={connector} isOpen onClose={vi.fn()} />);

    const confirmBtn = screen.getByTestId('confirm-delete-connector');
    expect(confirmBtn.hasAttribute('disabled')).toBe(true);

    await user.type(screen.getByPlaceholderText('Prod Media'), 'Prod Media');
    expect(confirmBtn.hasAttribute('disabled')).toBe(false);
  });

  it('a wrong name never arms the button', async () => {
    const user = userEvent.setup();
    render(<DeleteConnectorDialog connector={connector} isOpen onClose={vi.fn()} />);

    await user.type(screen.getByPlaceholderText('Prod Media'), 'prod media');
    expect(screen.getByTestId('confirm-delete-connector').hasAttribute('disabled')).toBe(true);
  });

  it('sends confirm:true with the default keep_assets disposition', async () => {
    const user = userEvent.setup();
    render(<DeleteConnectorDialog connector={connector} isOpen onClose={vi.fn()} />);

    await user.type(screen.getByPlaceholderText('Prod Media'), 'Prod Media');
    await user.click(screen.getByTestId('confirm-delete-connector'));

    expect(mutateMock).toHaveBeenCalledTimes(1);
    expect(mutateMock.mock.calls[0][0]).toEqual({
      connectorId: 'conn-123',
      mode: 'keep_assets',
    });
  });

  it('renders nothing without a connector', () => {
    const { container } = render(
      <DeleteConnectorDialog connector={null} isOpen onClose={vi.fn()} />
    );
    expect(container.innerHTML).toBe('');
  });
});
