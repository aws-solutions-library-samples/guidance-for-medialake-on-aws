import { render, screen } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { ReactNode } from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { WebhookDeliveries } from '../components/WebhookDeliveries';
import type { WebhookDelivery } from '../types';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, opts?: Record<string, unknown>) =>
      opts?.id ? `${key}:${String(opts.id)}` : key,
  }),
}));
vi.mock('@/utils/logger');
vi.mock('@tanstack/react-router', () => ({
  Link: ({
    to,
    search,
    children,
    ...rest
  }: {
    to: string;
    search?: Record<string, unknown>;
    children: ReactNode;
  }) => (
    <a href={`${to}?executionId=${String(search?.executionId ?? '')}`} {...rest}>
      {children}
    </a>
  ),
}));

const get = vi.fn();
vi.mock('@/shared/api', () => ({
  api: { get: (...args: unknown[]) => get(...args), post: vi.fn() },
}));

function wrap(children: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return <QueryClientProvider client={client}>{children}</QueryClientProvider>;
}

const ROWS: WebhookDelivery[] = [
  { type: 'rejection', at: 1700000000, httpStatus: 413, code: 'body_too_large' },
  { type: 'rejection', at: 1700000001, httpStatus: 401, code: 'some_new_reason' },
  {
    type: 'delivery',
    at: 1700000002,
    deliveryId: 'dlv_1',
    status: 'accepted',
    executionId: 'pipe-1-abcdef0123456789',
    runStatus: 'started',
    replayOf: 'dlv_0',
  },
];

beforeEach(() => get.mockReset());

describe('WebhookDeliveries', () => {
  it('words refusals for a person and keeps the code as secondary detail', async () => {
    get.mockResolvedValue({ data: { items: ROWS, nextCursor: null } });
    render(wrap(<WebhookDeliveries endpointId="whk_x" canReplay={false} />));
    expect(
      await screen.findByText('WEBHOOKS.DELIVERIES.REFUSAL.BODY_TOO_LARGE')
    ).toBeInTheDocument();
    expect(screen.getByText('(413 body_too_large)')).toBeInTheDocument();
    // An unknown code still shows its raw value rather than nothing.
    expect(screen.getByText('some_new_reason')).toBeInTheDocument();
  });

  it('links an accepted delivery to its run and names the replay source', async () => {
    get.mockResolvedValue({ data: { items: ROWS, nextCursor: null } });
    render(wrap(<WebhookDeliveries endpointId="whk_x" canReplay={false} />));
    const link = await screen.findByRole('link', { name: 'WEBHOOKS.DELIVERIES.OPEN_RUN' });
    expect(link).toHaveAttribute(
      'href',
      '/workflows/executions?executionId=pipe-1-abcdef0123456789'
    );
    expect(screen.getByText('WEBHOOKS.DELIVERIES.REPLAY_OF:dlv_0')).toBeInTheDocument();
  });
});
