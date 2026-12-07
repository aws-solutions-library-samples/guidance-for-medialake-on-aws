import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { ReactNode } from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { WebhookTriggerSection } from '../components/WebhookTriggerSection';
import type { WebhookEndpoint } from '../types';

vi.mock('@/i18n', () => ({
  useI18n: () => ({ t: (key: string) => key }),
}));
vi.mock('@/utils/logger');

const granted = new Set<string>();
vi.mock('@/authorization', () => ({
  usePermission: () => ({
    can: (action: string, subject: string) => granted.has(`${action}:${subject}`),
  }),
}));

const get = vi.fn();
const post = vi.fn();
vi.mock('@/shared/api', () => ({
  api: {
    get: (...args: unknown[]) => get(...args),
    post: (...args: unknown[]) => post(...args),
    patch: vi.fn(),
    put: vi.fn(),
    delete: vi.fn(),
  },
}));

const ENDPOINT: WebhookEndpoint = {
  endpointId: 'whk_abcdefghijklmnopqrstuvwxyz234567',
  url: 'https://hooks.appexample.com/hooks/whk_abcdefghijklmnopqrstuvwxyz234567',
  kind: 'trigger',
  status: 'inactive',
  target: { pipelineId: 'pipe-1', triggerInstanceId: 'n_hook' },
  auth: {
    mode: 'all',
    verifiers: [{ type: 'standard_webhooks', config: { secretRef: 'signing' } }],
  },
  secrets: [{ ref: 'signing', rotating: false, previousValidUntil: null }],
  mapping: { params: {} },
  description: '',
  configVersion: 1,
  expiresAt: null,
};

function wrap(children: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return <QueryClientProvider client={client}>{children}</QueryClientProvider>;
}

beforeEach(() => {
  granted.clear();
  get.mockReset();
  post.mockReset();
});

describe('WebhookTriggerSection', () => {
  it('asks for a save before a new pipeline has an id', () => {
    granted.add('read:Webhook');
    render(wrap(<WebhookTriggerSection pipelineId={undefined} instanceId="n_hook" />));
    expect(screen.getByText('WEBHOOKS.NODE.SAVE_FIRST')).toBeInTheDocument();
    expect(get).not.toHaveBeenCalled();
  });

  it('looks the endpoint up by pipeline and node instance and shows its URL', async () => {
    granted.add('read:Webhook');
    get.mockResolvedValue({ data: { items: [ENDPOINT], nextCursor: null } });
    render(wrap(<WebhookTriggerSection pipelineId="pipe-1" instanceId="n_hook" />));
    expect(await screen.findByTestId('webhook-url')).toHaveTextContent(ENDPOINT.url);
    expect(get).toHaveBeenCalledWith('webhooks?pipelineId=pipe-1&triggerInstanceId=n_hook');
  });

  it('creates the endpoint and shows the generated secret once', async () => {
    granted.add('read:Webhook');
    granted.add('create:Webhook');
    get.mockResolvedValue({ data: { items: [], nextCursor: null } });
    post.mockResolvedValue({ data: { ...ENDPOINT, revealedSecrets: { signing: 'whsec_once' } } });
    render(wrap(<WebhookTriggerSection pipelineId="pipe-1" instanceId="n_hook" />));

    await userEvent.click(await screen.findByRole('button', { name: 'WEBHOOKS.NODE.CREATE' }));

    await waitFor(() => expect(post).toHaveBeenCalledTimes(1));
    const [path, body] = post.mock.calls[0] as [string, Record<string, unknown>];
    expect(path).toBe('webhooks');
    expect(body).toMatchObject({
      kind: 'trigger',
      target: { pipelineId: 'pipe-1', triggerInstanceId: 'n_hook' },
      secrets: [{ ref: 'signing', generate: 'standard_webhooks' }],
    });
    expect(await screen.findByText('whsec_once')).toBeInTheDocument();
    expect(screen.getByTestId('webhook-url')).toHaveTextContent(ENDPOINT.url);
    // The create button unmounted; focus must land in the new panel, not on <body>,
    // so a keyboard user keeps their place and Escape still reaches the dialog.
    expect(screen.getByTestId('webhook-url')).toHaveFocus();
  });

  it('shows an expired endpoint as expired, not as accepting requests', async () => {
    granted.add('read:Webhook');
    granted.add('update:Webhook');
    get.mockResolvedValue({
      data: {
        items: [{ ...ENDPOINT, status: 'active', expiresAt: 1, expired: true }],
        nextCursor: null,
      },
    });
    render(wrap(<WebhookTriggerSection pipelineId="pipe-1" instanceId="n_hook" />));
    expect(await screen.findByText('WEBHOOKS.STATUS.EXPIRED')).toBeInTheDocument();
    expect(screen.queryByText('WEBHOOKS.STATUS.ACTIVE')).not.toBeInTheDocument();
    expect(screen.queryByRole('switch')).not.toBeInTheDocument();
  });

  it('without create rights, does not offer creation', async () => {
    granted.add('read:Webhook');
    get.mockResolvedValue({ data: { items: [], nextCursor: null } });
    render(wrap(<WebhookTriggerSection pipelineId="pipe-1" instanceId="n_hook" />));
    expect(await screen.findByText('WEBHOOKS.NODE.NOT_CREATED')).toBeInTheDocument();
  });
});
