/**
 * The store-webhook status of a webhook-mode connector, against a mocked API: every
 * state of the webhook design, the retry after a failed activation, the key rotation with its
 * confirmation, and the reason codes read in the user's language.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { ReactNode } from 'react';
import type { Connector, ConnectorWebhook } from '../types';

const get = vi.fn();
const post = vi.fn();
vi.mock('@/shared/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/api')>();
  return {
    ...actual,
    api: {
      ...actual.api,
      get: (...args: unknown[]) => get(...args),
      post: (...args: unknown[]) => post(...args),
    },
  };
});

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, params?: Record<string, unknown>) => {
      const code = key.match(/^settings:CONNECTORS\.WEBHOOK\.REASON\.(.+)$/)?.[1];
      if (code) return `reason:${code}`;
      return params ? `${key}:${JSON.stringify(params)}` : key;
    },
  }),
}));

vi.mock('@/authorization', () => ({
  PermissionGate: ({ children }: { children: ReactNode }) => <>{children}</>,
}));

const { toastSuccess, toastError } = vi.hoisted(() => ({
  toastSuccess: vi.fn(),
  toastError: vi.fn(),
}));
vi.mock('@/shared/components/ui/primitives', async (importOriginal) => {
  const actual = await importOriginal<Record<string, unknown>>();
  return { ...actual, toast: { success: toastSuccess, error: toastError } };
});

import { ApiError } from '@/shared/api';
import { connectorKeys } from '../api';
import { ConnectorWebhookStatus } from '../components/ConnectorWebhookStatus';

function connectorWith(webhook: ConnectorWebhook | undefined, config = {}): Connector {
  return {
    connectorId: 'conn-1',
    name: 'Store',
    connectorType: 'tams',
    status: 'active',
    config,
    capabilities: ['sources', 'notify'],
    ownership: 'external',
    objectCount: 0,
    totalSize: 0,
    createdAt: '2026-11-01T00:00:00Z',
    updatedAt: '2026-11-01T00:00:00Z',
    webhook,
  } as unknown as Connector;
}

function renderStatus(connector: Connector) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  client.setQueryData(connectorKeys.detail(connector.connectorId), connector);
  get.mockResolvedValue({ data: connector });
  return render(
    <QueryClientProvider client={client}>
      <ConnectorWebhookStatus connector={connector} />
    </QueryClientProvider>
  );
}

beforeEach(() => {
  get.mockReset();
  post.mockReset();
  toastSuccess.mockReset();
  toastError.mockReset();
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

describe('ConnectorWebhookStatus', () => {
  it('renders nothing for a connector that never asked for webhook mode', () => {
    renderStatus(connectorWith(undefined));
    expect(screen.queryByTestId('connector-webhook-status')).toBeNull();
  });

  it.each([
    ['activating', 'CONNECTORS.WEBHOOK.STATE.ACTIVATING'],
    ['active', 'CONNECTORS.WEBHOOK.STATE.ACTIVE'],
    ['repairing', 'CONNECTORS.WEBHOOK.STATE.REPAIRING'],
    ['degraded', 'CONNECTORS.WEBHOOK.STATE.DEGRADED'],
    ['deactivating', 'CONNECTORS.WEBHOOK.STATE.DEACTIVATING'],
  ] as const)('shows the %s state', (state, key) => {
    renderStatus(connectorWith({ state }));
    expect(screen.getByTestId('connector-webhook-status').dataset.state).toBe(state);
    expect(screen.getByTestId('connector-webhook-state').textContent).toBe(key);
  });

  it('reads Paused, not Active, while the connector is paused', () => {
    renderStatus(connectorWith({ state: 'active', paused: true }));
    expect(screen.getByTestId('connector-webhook-state').textContent).toBe(
      'CONNECTORS.WEBHOOK.STATE.PAUSED'
    );
    cleanup();
    renderStatus({ ...connectorWith({ state: 'active' }), status: 'inactive' } as Connector);
    expect(screen.getByTestId('connector-webhook-state').textContent).toBe(
      'CONNECTORS.WEBHOOK.STATE.PAUSED'
    );
  });

  it('offers no action while the webhook is being set up or turned off', () => {
    renderStatus(connectorWith({ state: 'activating' }));
    expect(screen.queryByTestId('webhook-retry-btn')).toBeNull();
    expect(screen.queryByTestId('webhook-rotate-btn')).toBeNull();
    cleanup();
    renderStatus(connectorWith({ state: 'deactivating' }));
    expect(screen.queryByTestId('webhook-rotate-btn')).toBeNull();
  });

  it('says why activation failed, in the user language, and retries it', async () => {
    const user = userEvent.setup();
    const failed = connectorWith({
      state: 'activation_failed',
      lastError: { code: 'WEBHOOK_ACTIVATION_FAILED', reason: 'WEBHOOK_GATE_UNVERIFIED' },
    });
    post.mockResolvedValue({ data: connectorWith({ state: 'activating' }) });
    renderStatus(failed);

    const state = screen.getByTestId('connector-webhook-state');
    expect(state.getAttribute('role')).toBe('alert');
    expect(state.textContent).toBe(
      'CONNECTORS.WEBHOOK.ACTIVATION_FAILED:{"reason":"reason:WEBHOOK_GATE_UNVERIFIED"}'
    );
    expect(screen.queryByTestId('webhook-rotate-btn')).toBeNull();

    await user.click(screen.getByTestId('webhook-retry-btn'));
    await waitFor(() => expect(post).toHaveBeenCalledWith('connectors/conn-1/webhook/activate'));
    expect(toastError).not.toHaveBeenCalled();
  });

  it('falls back to the server message for a reason without copy', () => {
    renderStatus(
      connectorWith({
        state: 'activation_failed',
        lastError: {
          code: 'WEBHOOK_ACTIVATION_FAILED',
          reason: 'STORE_AUTH_FAILED',
          message: 'The store refused the credentials',
        },
      })
    );
    expect(screen.getByTestId('connector-webhook-state').textContent).toContain(
      'The store refused the credentials'
    );
  });

  it('a refused retry is told in the user language', async () => {
    const user = userEvent.setup();
    post.mockRejectedValue(
      new ApiError({
        success: false,
        status: 409,
        error: {
          code: 'WEBHOOK_TRANSITION_IN_PROGRESS',
          message: 'The store webhook is being set up or turned off',
        },
      } as never)
    );
    renderStatus(connectorWith({ state: 'activation_failed', lastError: { code: 'X' } }));
    await user.click(screen.getByTestId('webhook-retry-btn'));
    await waitFor(() =>
      expect(toastError).toHaveBeenCalledWith('reason:WEBHOOK_TRANSITION_IN_PROGRESS')
    );
  });

  it('shows why a degraded webhook is not working', () => {
    renderStatus(
      connectorWith({ state: 'degraded', lastError: { code: 'WEBHOOK_WORKER_UNCONFIGURED' } })
    );
    expect(screen.getByTestId('webhook-problem').textContent).toBe(
      'reason:WEBHOOK_WORKER_UNCONFIGURED'
    );
  });

  it('shows when the store last notified and when it was last repaired', () => {
    vi.useFakeTimers({ toFake: ['Date'] });
    vi.setSystemTime(new Date('2026-11-09T12:00:00Z'));
    renderStatus(
      connectorWith({
        state: 'active',
        lastDeliveryAt: '2026-11-09T11:59:30Z',
        repairedAt: '2026-11-09T10:00:00Z',
      })
    );
    expect(screen.getByTestId('webhook-last-delivery').textContent).toBe(
      'CONNECTORS.WEBHOOK.LAST_DELIVERY:{"age":"CONNECTORS.SOURCES.DURATION.SECONDS:{\\"value\\":\\"30\\"}"}'
    );
    expect(screen.getByTestId('webhook-last-repair').textContent).toBe(
      'CONNECTORS.WEBHOOK.LAST_REPAIR:{"age":"CONNECTORS.SOURCES.DURATION.HOURS:{\\"value\\":\\"2.0\\"}"}'
    );
  });

  it.each(['active', 'repairing', 'degraded'] as const)(
    'rotates the key of a %s webhook after a confirmation naming the grace',
    async (state) => {
      const user = userEvent.setup();
      post.mockResolvedValue({ data: { connectorId: 'conn-1', rotation: 'requested' } });
      // A 10-minute safety check: G = 90 + 2 × 600 + 1800 = 3090 s → 52 minutes.
      renderStatus(connectorWith({ state }, { reconcileIntervalMinutes: 10 }));

      await user.click(screen.getByTestId('webhook-rotate-btn'));
      expect(
        await screen.findByText('CONNECTORS.WEBHOOK.ROTATE_CONFIRM:{"minutes":52}')
      ).toBeTruthy();
      expect(post).not.toHaveBeenCalled();

      await user.click(screen.getByTestId('confirm-rotate-webhook-key'));
      await waitFor(() => expect(post).toHaveBeenCalledWith('connectors/conn-1/webhook/rotate'));
      await waitFor(() => expect(toastSuccess).toHaveBeenCalledWith('CONNECTORS.WEBHOOK.ROTATED'));
    }
  );

  it('the default safety check gives a 42-minute grace', async () => {
    const user = userEvent.setup();
    renderStatus(connectorWith({ state: 'active' }));
    await user.click(screen.getByTestId('webhook-rotate-btn'));
    expect(
      await screen.findByText('CONNECTORS.WEBHOOK.ROTATE_CONFIRM:{"minutes":42}')
    ).toBeTruthy();
  });

  it('does not offer a second rotation while one is in progress', () => {
    renderStatus(connectorWith({ state: 'active', rotationInProgress: true }));
    expect(
      (screen.getByTestId('webhook-rotate-btn') as HTMLButtonElement).disabled ||
        screen.getByTestId('webhook-rotate-btn').getAttribute('aria-disabled') === 'true' ||
        screen.getByTestId('webhook-rotate-btn').hasAttribute('data-disabled')
    ).toBe(true);
  });
});

describe('a Box connector', () => {
  it("shows Box webhooks and offers no key rotation: the keys are the integration's", () => {
    const box = {
      ...connectorWith({ state: 'active' } as ConnectorWebhook),
      connectorType: 'box',
    } as Connector;
    renderStatus(box);
    expect(screen.getByTestId('connector-webhook-status')).toHaveTextContent(
      'CONNECTORS.BOX.WEBHOOK.TITLE'
    );
    expect(screen.queryByTestId('webhook-rotate-btn')).toBeNull();
  });
});
