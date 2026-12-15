/**
 * Sync one watched source: offered only when the parent says the connector's type runs
 * its own sync (a worker-engine type), posts to the source's own sync route, and hands
 * the new sync's id back.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { ReactNode } from 'react';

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
    t: (key: string, params?: Record<string, unknown>) =>
      params ? `${key}:${JSON.stringify(params)}` : key,
  }),
}));

vi.mock('@tanstack/react-router', () => ({
  Link: ({ children }: { children: ReactNode }) => <a>{children}</a>,
}));

vi.mock('@/features/assets/api', () => ({ useAsset: () => ({ data: undefined }) }));

vi.mock('@/authorization', () => ({
  PermissionGate: ({ children }: { children: ReactNode }) => <>{children}</>,
}));

const toast = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn() }));
vi.mock('@/shared/components/ui/primitives', async (importOriginal) => {
  const actual = await importOriginal<Record<string, unknown>>();
  return { ...actual, toast };
});

import { ConnectorSourcesSection } from '../ConnectorSourcesSection';

const SYNC_LABEL = 'CONNECTORS.SOURCES.SYNC_ARIA:{"label":"Marketing"}';

function renderSection(props: { canSyncSources?: boolean; onSyncStarted?: (id: string) => void }) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <ConnectorSourcesSection connectorId="conn-1" {...props} />
    </QueryClientProvider>
  );
}

beforeEach(() => {
  get.mockResolvedValue({
    data: {
      items: [
        {
          sourceRef: '100',
          label: 'Marketing',
          status: 'watching',
          observedAt: '2026-12-09T00:00:00Z',
        },
      ],
    },
  });
  post.mockResolvedValue({ data: { syncId: 'sync-9', sourceRef: '100' } });
});

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

describe('syncing one source', () => {
  it('is not offered unless the type runs its own sync', async () => {
    renderSection({});
    expect(await screen.findByText('Marketing')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: SYNC_LABEL })).not.toBeInTheDocument();
  });

  it("posts to the source's sync route and hands back the sync id", async () => {
    const user = userEvent.setup();
    const onSyncStarted = vi.fn();
    renderSection({ canSyncSources: true, onSyncStarted });

    await user.click(await screen.findByRole('button', { name: SYNC_LABEL }));

    await waitFor(() => expect(post).toHaveBeenCalledWith('connectors/conn-1/sources/100/sync'));
    await waitFor(() => expect(onSyncStarted).toHaveBeenCalledWith('sync-9'));
    expect(toast.success).toHaveBeenCalled();
  });

  it('says why a sync was refused', async () => {
    const user = userEvent.setup();
    const { ApiError } = await import('@/shared/api');
    post.mockRejectedValue(
      new ApiError({
        status: 409,
        error: {
          code: 'CONFLICT',
          message: 'Connector is already syncing',
          correlationId: 'c',
          timestamp: '2026-12-09T00:00:00Z',
        },
      })
    );
    renderSection({ canSyncSources: true });

    await user.click(await screen.findByRole('button', { name: SYNC_LABEL }));
    await waitFor(() => expect(toast.error).toHaveBeenCalledWith('Connector is already syncing'));
  });
});
