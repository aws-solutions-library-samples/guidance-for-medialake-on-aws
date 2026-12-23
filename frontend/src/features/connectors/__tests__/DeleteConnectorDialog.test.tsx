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
import { act, render, cleanup, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import type { Connector } from '../types';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, params?: Record<string, unknown>) =>
      params ? `${key}:${JSON.stringify(params)}` : key,
  }),
}));

const permission = vi.hoisted(() => ({ canManage: true }));
vi.mock('@/authorization', () => ({
  usePermission: () => ({
    can: (action: string, subject: string) =>
      action === 'manage' && subject === 'Connector' ? permission.canManage : false,
  }),
}));

const mutateMock = vi.fn();
const refreshMock = vi.fn();
// What the detail read answers for a connector id (the dialog reads it for a list row).
const detailMock = vi.hoisted(() => vi.fn<(id: string) => unknown>());
vi.mock('../api', () => ({
  useDeleteConnector: () => ({ mutate: mutateMock, isPending: false }),
  useRefreshConnector: () => refreshMock,
  useConnector: (id: string) => ({ data: id ? detailMock(id) : undefined }),
}));

vi.mock('@tanstack/react-router', () => ({
  Link: ({ children }: { children: ReactNode }) => <a>{children}</a>,
}));

const mockToastError = vi.hoisted(() => vi.fn());
vi.mock('@/shared/components/ui/primitives', async (importOriginal) => {
  const actual = await importOriginal<Record<string, unknown>>();
  return {
    ...actual,
    toast: { success: vi.fn(), error: mockToastError },
  };
});

import type { ReactNode } from 'react';
import { ApiError } from '@/shared/api';
import { DeleteConnectorDialog } from '../components/DeleteConnectorDialog';
import { CLEANUP_GIVE_UP_MS, CLEANUP_RETRY_MS } from '../model/targeted';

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
    mutateMock.mockReset();
    refreshMock.mockReset();
    detailMock.mockReset();
    mockToastError.mockClear();
    permission.canManage = true;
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

  it('has no notice about other connectors copying into this one: no connector copies into another', async () => {
    const user = userEvent.setup();
    mutateMock.mockImplementation((_input, options: { onError: (e: unknown) => void }) =>
      options.onError(
        new ApiError({
          status: 409,
          error: {
            code: 'CONNECTOR_TARGETED' as never,
            message: 'Connector conn-123 receives copies from conn-box',
            correlationId: 'c',
            timestamp: '2026-12-09T00:00:00Z',
          },
        })
      )
    );
    render(<DeleteConnectorDialog connector={connector} isOpen onClose={vi.fn()} />);

    await user.type(screen.getByPlaceholderText('Prod Media'), 'Prod Media');
    await user.click(screen.getByTestId('confirm-delete-connector'));

    expect(screen.queryByTestId('connector-delete-targeted')).toBeNull();
    expect(mockToastError).toHaveBeenCalledWith('CONNECTORS.TOAST.DELETE_FAILED');
  });

  describe('while the connector cleans up', () => {
    const cleanupRefusal = () =>
      new ApiError({
        status: 409,
        error: {
          code: 'CLEANUP_IN_PROGRESS' as never,
          message: 'The connector is cleaning up',
          correlationId: 'c',
          timestamp: '2026-12-09T00:00:00Z',
        },
      });
    type Options = { onSuccess: () => void; onError: (e: unknown) => void };

    afterEach(() => {
      vi.useRealTimers();
    });

    async function confirm() {
      const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
      await user.type(screen.getByPlaceholderText('Prod Media'), 'Prod Media');
      await user.click(screen.getByTestId('confirm-delete-connector'));
    }

    it('says it is cleaning up and sends the same delete again until it succeeds', async () => {
      vi.useFakeTimers({ shouldAdvanceTime: true });
      let calls = 0;
      mutateMock.mockImplementation((_input, options: Options) => {
        calls += 1;
        if (calls < 3) options.onError(cleanupRefusal());
        else options.onSuccess();
      });
      const onDeleted = vi.fn();
      render(
        <DeleteConnectorDialog
          connector={connector}
          isOpen
          onClose={vi.fn()}
          onDeleted={onDeleted}
        />
      );
      await confirm();

      expect(screen.getByTestId('connector-delete-cleaning')).toHaveTextContent(
        'CONNECTORS.DELETE_DIALOG.CLEANING_UP'
      );
      expect(mockToastError).not.toHaveBeenCalled();

      await act(async () => {
        vi.advanceTimersByTime(CLEANUP_RETRY_MS);
      });
      await act(async () => {
        vi.advanceTimersByTime(CLEANUP_RETRY_MS);
      });

      expect(mutateMock).toHaveBeenCalledTimes(3);
      for (const [input] of mutateMock.mock.calls) {
        expect(input).toEqual({ connectorId: 'conn-123', mode: 'keep_assets' });
      }
      expect(onDeleted).toHaveBeenCalledTimes(1);
    });

    it('stops on a different refusal and shows it', async () => {
      vi.useFakeTimers({ shouldAdvanceTime: true });
      let calls = 0;
      mutateMock.mockImplementation((_input, options: Options) => {
        calls += 1;
        options.onError(calls === 1 ? cleanupRefusal() : new Error('boom'));
      });
      render(<DeleteConnectorDialog connector={connector} isOpen onClose={vi.fn()} />);
      await confirm();
      await act(async () => {
        vi.advanceTimersByTime(CLEANUP_RETRY_MS);
      });

      expect(mutateMock).toHaveBeenCalledTimes(2);
      expect(screen.queryByTestId('connector-delete-cleaning')).not.toBeInTheDocument();
      expect(mockToastError).toHaveBeenCalledWith('CONNECTORS.TOAST.DELETE_FAILED');
    });

    it('gives up after ten minutes with a clear message', async () => {
      vi.useFakeTimers({ shouldAdvanceTime: true });
      mutateMock.mockImplementation((_input, options: Options) =>
        options.onError(cleanupRefusal())
      );
      render(<DeleteConnectorDialog connector={connector} isOpen onClose={vi.fn()} />);
      await confirm();

      for (let waited = 0; waited <= CLEANUP_GIVE_UP_MS; waited += CLEANUP_RETRY_MS) {
        await act(async () => {
          vi.advanceTimersByTime(CLEANUP_RETRY_MS);
        });
      }

      expect(screen.getByTestId('connector-delete-cleanup-timeout')).toHaveTextContent(
        'CONNECTORS.DELETE_DIALOG.CLEANUP_TIMEOUT'
      );
      expect(screen.queryByTestId('connector-delete-cleaning')).not.toBeInTheDocument();
      const sent = mutateMock.mock.calls.length;
      await act(async () => {
        vi.advanceTimersByTime(CLEANUP_RETRY_MS * 3);
      });
      expect(mutateMock).toHaveBeenCalledTimes(sent);
    });

    it('stops sending when the dialog is closed', async () => {
      vi.useFakeTimers({ shouldAdvanceTime: true });
      mutateMock.mockImplementation((_input, options: Options) =>
        options.onError(cleanupRefusal())
      );
      const { rerender } = render(
        <DeleteConnectorDialog connector={connector} isOpen onClose={vi.fn()} />
      );
      await confirm();
      rerender(<DeleteConnectorDialog connector={connector} isOpen={false} onClose={vi.fn()} />);
      await act(async () => {
        vi.advanceTimersByTime(CLEANUP_RETRY_MS * 3);
      });
      expect(mutateMock).toHaveBeenCalledTimes(1);
    });
  });

  it('keeps the generic failure for any other refusal', async () => {
    const user = userEvent.setup();
    mutateMock.mockImplementation((_input, options: { onError: (e: unknown) => void }) =>
      options.onError(new Error('boom'))
    );
    render(<DeleteConnectorDialog connector={connector} isOpen onClose={vi.fn()} />);
    await user.type(screen.getByPlaceholderText('Prod Media'), 'Prod Media');
    await user.click(screen.getByTestId('confirm-delete-connector'));

    expect(mockToastError).toHaveBeenCalledWith('CONNECTORS.TOAST.DELETE_FAILED');
  });

  it('renders nothing without a connector', () => {
    const { container } = render(
      <DeleteConnectorDialog connector={null} isOpen onClose={vi.fn()} />
    );
    expect(container.innerHTML).toBe('');
  });

  describe('the delete dialog says what it keeps, by connector type', () => {
    it('keeps the S3 text for an S3 connector', () => {
      render(<DeleteConnectorDialog connector={connector} isOpen onClose={vi.fn()} />);
      expect(screen.getByText('CONNECTORS.DELETE_DIALOG.SOURCE_SAFE')).toBeInTheDocument();
    });

    it('says the copies and the landing bucket stay, with no deployment line, for a landing connector whose declaration has no setup', () => {
      const landing = {
        ...connector,
        connectorType: 'made-up-landing-2',
        sourceStorage: { provider: 'made-up' },
        landingBucket: { name: 'ml-landing' },
        declaration: { declared: true, landingBucket: {} },
      } as unknown as Connector;
      render(<DeleteConnectorDialog connector={landing} isOpen onClose={vi.fn()} />);
      expect(
        screen.getByText('CONNECTORS.DELETE_DIALOG.SOURCE_SAFE_LANDING_KEPT')
      ).toBeInTheDocument();
      expect(screen.queryByText('CONNECTORS.DELETE_DIALOG.SOURCE_SAFE_LANDING')).toBeNull();
      expect(screen.queryByText('CONNECTORS.DELETE_DIALOG.SOURCE_SAFE')).toBeNull();
    });

    it('reads the declaration of a list row from the detail: no setup means no deployment line', () => {
      detailMock.mockReturnValue({ declaration: { declared: true } });
      const row = {
        ...connector,
        sourceStorage: { provider: 'made-up' },
        landingBucket: { name: 'ml-landing' },
      } as unknown as Connector;
      render(<DeleteConnectorDialog connector={row} isOpen onClose={vi.fn()} />);
      expect(
        screen.getByText('CONNECTORS.DELETE_DIALOG.SOURCE_SAFE_LANDING_KEPT')
      ).toBeInTheDocument();
    });

    it('reads the declaration of a list row from the detail: a setup means the deployment line', () => {
      detailMock.mockReturnValue({ declaration: { declared: true, setup: { kind: 'git' } } });
      const row = {
        ...connector,
        sourceStorage: { provider: 'made-up' },
        landingBucket: { name: 'ml-landing' },
      } as unknown as Connector;
      render(<DeleteConnectorDialog connector={row} isOpen onClose={vi.fn()} />);
      expect(screen.getByText('CONNECTORS.DELETE_DIALOG.SOURCE_SAFE_LANDING')).toBeInTheDocument();
    });

    it('says the deployment must be removed by the customer for a connector with a source storage and a landing bucket', () => {
      const landing = {
        ...connector,
        connectorType: 'made-up-landing',
        sourceStorage: { provider: 'made-up', bucket: 'src' },
        landingBucket: { name: 'ml-landing', region: 'us-east-1' },
      } as unknown as Connector;
      render(<DeleteConnectorDialog connector={landing} isOpen onClose={vi.fn()} />);
      expect(screen.getByText('CONNECTORS.DELETE_DIALOG.SOURCE_SAFE_LANDING')).toBeInTheDocument();
      expect(screen.queryByText('CONNECTORS.DELETE_DIALOG.SOURCE_SAFE')).toBeNull();
      expect(screen.queryByText('CONNECTORS.BOX.DELETE_DIALOG.SOURCE_SAFE')).toBeNull();
    });
  });

  describe('when the worker clean-up fails', () => {
    type Options = { onSuccess: (data?: unknown) => void; onError: (e: unknown) => void };
    const cleanupFailure = () =>
      new ApiError({
        status: 502,
        error: {
          code: 'WORKER_FAILED' as never,
          message:
            'The connector could not be prepared for deletion (boom). Nothing was deleted; try again.',
          correlationId: 'c',
          timestamp: '2026-12-09T00:00:00Z',
        },
      });
    const forcedAnswer = {
      forced: true,
      rowsPending: true,
      mayRemain: [
        { kind: 'source_webhooks', message: 'Webhooks may remain' },
        { kind: 'open_uploads', message: 'Uploads may remain' },
      ],
    };

    async function failFirstDelete(onForced?: (options: Options) => void) {
      const user = userEvent.setup();
      mutateMock.mockImplementation((input: { force?: boolean }, options: Options) => {
        if (input.force) onForced?.(options);
        else options.onError(cleanupFailure());
      });
      const onDeleted = vi.fn();
      const onClose = vi.fn();
      render(
        <DeleteConnectorDialog
          connector={connector}
          isOpen
          onClose={onClose}
          onDeleted={onDeleted}
        />
      );
      await user.type(screen.getByPlaceholderText('Prod Media'), 'Prod Media');
      await user.click(screen.getByTestId('confirm-delete-connector'));
      return { user, onDeleted, onClose };
    }

    it('offers Delete anyway to a user who holds connectors:manage', async () => {
      await failFirstDelete();
      expect(screen.getByTestId('connector-delete-cleanup-failed')).toBeInTheDocument();
      expect(screen.getByTestId('connector-delete-anyway')).toBeInTheDocument();
      expect(mockToastError).not.toHaveBeenCalled();
    });

    it('hides Delete anyway from a user without that right', async () => {
      permission.canManage = false;
      await failFirstDelete();
      expect(screen.getByTestId('connector-delete-cleanup-failed')).toBeInTheDocument();
      expect(screen.queryByTestId('connector-delete-anyway')).toBeNull();
    });

    it('does not offer it for a refusal that is not a failed clean-up', async () => {
      const user = userEvent.setup();
      mutateMock.mockImplementation((_input, options: Options) => options.onError(new Error('x')));
      render(<DeleteConnectorDialog connector={connector} isOpen onClose={vi.fn()} />);
      await user.type(screen.getByPlaceholderText('Prod Media'), 'Prod Media');
      await user.click(screen.getByTestId('confirm-delete-connector'));
      expect(screen.queryByTestId('connector-delete-anyway')).toBeNull();
    });

    it('asks a second time before it sends force: true', async () => {
      const { user } = await failFirstDelete();
      await user.click(screen.getByTestId('connector-delete-anyway'));
      expect(mutateMock).toHaveBeenCalledTimes(1);
      expect(screen.getByTestId('connector-delete-force-confirm')).toBeInTheDocument();

      await user.click(screen.getByTestId('connector-delete-force-confirm-btn'));
      expect(mutateMock).toHaveBeenCalledTimes(2);
      expect(mutateMock.mock.calls[1][0]).toEqual({
        connectorId: 'conn-123',
        mode: 'keep_assets',
        force: true,
      });
    });

    it('shows what may remain and what is pending, and leaves the page on close', async () => {
      const { user, onDeleted } = await failFirstDelete((options) =>
        options.onSuccess(forcedAnswer)
      );
      await user.click(screen.getByTestId('connector-delete-anyway'));
      await user.click(screen.getByTestId('connector-delete-force-confirm-btn'));

      const result = screen.getByTestId('connector-delete-forced-result');
      expect(result).toHaveTextContent('CONNECTORS.DELETE_DIALOG.MAY_REMAIN.SOURCE_WEBHOOKS');
      expect(result).toHaveTextContent('CONNECTORS.DELETE_DIALOG.MAY_REMAIN.OPEN_UPLOADS');
      expect(screen.getByTestId('connector-delete-rows-pending')).toBeInTheDocument();
      expect(onDeleted).not.toHaveBeenCalled();

      await user.click(screen.getByTestId('connector-delete-forced-close'));
      expect(refreshMock).toHaveBeenCalledWith('conn-123');
      expect(onDeleted).toHaveBeenCalledTimes(1);
    });

    it('says plainly that the right is missing when the forced delete answers 403', async () => {
      const { user } = await failFirstDelete((options) =>
        options.onError(
          new ApiError({
            status: 403,
            error: {
              code: 'FORBIDDEN' as never,
              message: 'Deleting a connector anyway requires connectors:manage',
              correlationId: 'c',
              timestamp: '2026-12-09T00:00:00Z',
            },
          })
        )
      );
      await user.click(screen.getByTestId('connector-delete-anyway'));
      await user.click(screen.getByTestId('connector-delete-force-confirm-btn'));
      expect(screen.getByTestId('connector-delete-force-forbidden')).toHaveTextContent(
        'CONNECTORS.DELETE_DIALOG.FORCE_FORBIDDEN'
      );
      expect(mockToastError).not.toHaveBeenCalled();
    });
  });
});
