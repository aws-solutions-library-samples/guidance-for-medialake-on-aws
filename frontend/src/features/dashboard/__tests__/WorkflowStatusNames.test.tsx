/**
 * WorkflowStatusWidget — the Object column shows the asset's name, through the REAL
 * enrichment hook (only the HTTP transport is stubbed). On a test deployment the column kept
 * showing raw ids after the names had loaded.
 */

import '@testing-library/jest-dom';
import { describe, it, expect, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { ReactNode } from 'react';

class NoopResizeObserver {
  observe() {}
  unobserve() {}
  disconnect() {}
}
globalThis.ResizeObserver = NoopResizeObserver as unknown as typeof ResizeObserver;

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, opts?: Record<string, unknown>) => {
      if (opts) return `${key}:${JSON.stringify(opts)}`;
      return key;
    },
  }),
}));

vi.mock('@/utils/logger', () => ({
  logger: { debug: vi.fn(), info: vi.fn(), warn: vi.fn(), error: vi.fn() },
}));

vi.mock('@tanstack/react-router', () => ({
  useNavigate: () => vi.fn(),
}));

const { mockUseExecutionsInfinite } = vi.hoisted(() => ({
  mockUseExecutionsInfinite: vi.fn(),
}));

vi.mock('@/features/pipelines/api/executions', () => ({
  executionKeys: {
    all: ['executions'],
    lists: () => ['executions', 'list'],
    details: () => ['executions', 'detail'],
    detail: (id: string) => ['executions', 'detail', id],
  },
  useExecutionsInfinite: mockUseExecutionsInfinite,
}));

vi.mock('@/features/pipelines', () => ({
  useExecutionWebSocket: vi.fn(() => ({
    isConnected: true,
    status: 'live',
    refetching: false,
    showPausedIndicator: false,
  })),
  StatusPill: ({ status }: { status: string }) => <span data-testid="status-pill">{status}</span>,
  PlaybackCoverageBadge: ({ terminal }: { terminal: boolean }) => (
    <span data-testid="playback-coverage">{terminal ? 'terminal' : 'active'}</span>
  ),
  isRunTerminal: (run: { status?: string }) =>
    ['succeeded', 'failed', 'timed_out', 'aborted', 'cached'].includes(run.status ?? ''),
}));

vi.mock('@/features/pipelines/components/execution-columns', () => ({
  formatDuration: (s?: number) => (s != null ? `${s}s` : '—'),
}));

vi.mock('@/shared/utils/format', () => ({
  formatDateTime: (d: string) => d,
}));

vi.mock('@/shared/utils', () => ({
  formatDate: (d: string) => d,
}));

const { mockApiGet } = vi.hoisted(() => ({ mockApiGet: vi.fn() }));
// Partial mock: FavoritesWidget now pulls the cards barrel into the graph,
// which needs the real `createQueryKeys` (and friends) from this module. Only
// the transport is stubbed.
vi.mock('@/shared/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/api')>();
  return {
    ...actual,
    api: { get: mockApiGet },
    ApiError: { isApiError: () => false },
  };
});

vi.mock('../hooks/useWidgetConfig', () => ({
  useWidgetConfig: () => ({
    filters: {},
    getFilter: (key: string) => (key === 'maxItems' ? 20 : undefined),
    filterSchema: undefined,
  }),
}));

import { WorkflowStatusWidget } from '../components/widgets/WorkflowStatusWidget';

const ASSET = '01a1ed2bca3d_27b5e6247359';

describe('WorkflowStatusWidget — object names', () => {
  it('replaces the raw asset id with the name once the lookup answers', async () => {
    mockUseExecutionsInfinite.mockReturnValue({
      data: {
        pages: [
          {
            data: {
              items: [
                {
                  executionId: 'exec-1',
                  pipelineId: 'p',
                  pipelineName: 'Default-Image-Pipeline',
                  status: 'succeeded',
                  startTime: '2026-11-18T05:40:00Z',
                  tenantId: 't1',
                  createdAt: '2026-11-18T05:40:00Z',
                  updatedAt: '2026-11-18T05:41:00Z',
                  involvedAssets: [ASSET],
                },
              ],
              pagination: { nextCursor: null, hasMore: false },
            },
          },
        ],
      },
      dataUpdatedAt: 1,
      isLoading: false,
      isFetchingNextPage: false,
      hasNextPage: false,
      isError: false,
      fetchNextPage: vi.fn(),
      refetch: vi.fn(),
    });
    mockApiGet.mockImplementation(async () => {
      await new Promise((r) => setTimeout(r, 50));
      return {
        data: { assetId: ASSET, title: 'harbour.png', assetType: 'image', representations: [] },
      };
    });
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const wrapper = ({ children }: { children: ReactNode }) => (
      <QueryClientProvider client={client}>{children}</QueryClientProvider>
    );
    render(<WorkflowStatusWidget widgetId="w-names" />, { wrapper });
    expect(await screen.findByText('harbour.png', {}, { timeout: 3000 })).toBeInTheDocument();
    expect(screen.queryByText(ASSET)).toBeNull();
  });
});
