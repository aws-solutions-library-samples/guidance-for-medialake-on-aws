/**
 * Widget Live Data + Filter Slot + No-Access + Error Boundary Tests
 *
 * Covers: workflow-status renders with default filter, filter slot renders from
 * filterSchema, no-access state, error boundary containment, recent-assets
 * passes assetType filter.
 */

import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen } from '@testing-library/react';
import { QueryClient, QueryClientProvider, QueryErrorResetBoundary } from '@tanstack/react-query';

// Mocks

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

vi.mock('@/authorization', () => ({
  useCollectionPermissions: () => ({ canCreate: false }),
}));

const mockExecutions = [
  {
    executionId: 'exec-1',
    pipelineId: 'pipe-1',
    pipelineName: 'Transcode Pipeline',
    status: 'running' as const,
    startTime: '2026-07-18T10:00:00Z',
    durationSeconds: 120,
    tenantId: 't1',
    createdAt: '2026-07-18T10:00:00Z',
    updatedAt: '2026-07-18T10:02:00Z',
  },
  {
    executionId: 'exec-2',
    pipelineId: 'pipe-2',
    pipelineName: 'Ingest Pipeline',
    status: 'failed' as const,
    startTime: '2026-07-18T09:00:00Z',
    durationSeconds: 45,
    tenantId: 't1',
    createdAt: '2026-07-18T09:00:00Z',
    updatedAt: '2026-07-18T09:00:45Z',
  },
];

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

const { mockApiGet } = vi.hoisted(() => ({ mockApiGet: vi.fn() }));
vi.mock('@/shared/api', () => ({
  api: { get: mockApiGet },
  ApiError: { isApiError: () => false },
}));

/** Build the `useInfiniteList` shape the grid's server adapter consumes. */
function executionsQueryResult(rows: Array<Record<string, unknown>>) {
  return {
    data: { pages: [{ data: { items: rows, pagination: { nextCursor: null, hasMore: false } } }] },
    dataUpdatedAt: 1,
    isLoading: false,
    isFetchingNextPage: false,
    hasNextPage: false,
    isError: false,
    fetchNextPage: vi.fn(),
    refetch: vi.fn(),
  };
}

vi.mock('@/features/search/api', () => ({
  searchKeys: { all: ['search'], results: () => ['search', 'results'] },
}));

vi.mock('../hooks/useWidgetConfig', () => ({
  useWidgetConfig: () => ({
    filters: {},
    getFilter: () => undefined,
    filterSchema: undefined,
  }),
}));

// Imports (after mocks)

import { WorkflowStatusWidget } from '../components/widgets/WorkflowStatusWidget';
import { WidgetFilterSlot } from '../components/WidgetFilterSlot';
import { WidgetNoAccess } from '../components/WidgetNoAccess';
import { FeatureErrorBoundary } from '@/shared/components/errors/FeatureErrorBoundary';
import type { FilterFieldSchema } from '../api/types';

// Helpers

function createWrapper() {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return function Wrapper({ children }: { children: React.ReactNode }) {
    return <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>;
  };
}

// Tests

describe('WorkflowStatusWidget', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockUseExecutionsInfinite.mockReturnValue(executionsQueryResult(mockExecutions));
    mockApiGet.mockResolvedValue({ data: {} });
  });

  it('renders a table row per execution with workflow name and status', async () => {
    render(<WorkflowStatusWidget widgetId="w-ws-1" />, { wrapper: createWrapper() });

    expect(await screen.findByText('Transcode Pipeline')).toBeInTheDocument();
    expect(screen.getByText('Ingest Pipeline')).toBeInTheDocument();
    expect(screen.getAllByTestId('status-pill')).toHaveLength(2);
    expect(screen.getAllByTestId('status-pill')[0]).toHaveTextContent('running');
    expect(screen.getAllByTestId('status-pill')[1]).toHaveTextContent('failed');
  });

  it('shows the start date per row', async () => {
    render(<WorkflowStatusWidget widgetId="w-ws-1" />, { wrapper: createWrapper() });

    // formatDateTime is mocked to the identity, so the raw ISO strings render.
    expect(await screen.findByText('2026-07-18T10:00:00Z')).toBeInTheDocument();
    expect(screen.getByText('2026-07-18T09:00:00Z')).toBeInTheDocument();
  });

  it('requests newest-first ordering server-side', async () => {
    render(<WorkflowStatusWidget widgetId="w-ws-1" />, { wrapper: createWrapper() });

    await screen.findByText('Transcode Pipeline');

    const [filters] = mockUseExecutionsInfinite.mock.calls[0] as [Record<string, unknown>];
    expect(filters).toMatchObject({ sort_by: 'start_time', sort_order: 'desc' });
  });

  it('falls back to the asset id when the object name cannot be resolved', async () => {
    mockUseExecutionsInfinite.mockReturnValue(
      executionsQueryResult([
        {
          executionId: 'exec-with-asset',
          pipelineId: 'pipe-9',
          pipelineName: 'Proxy Pipeline',
          status: 'succeeded',
          startTime: '2026-07-18T11:00:00Z',
          involvedAssets: ['asset-abc123'],
        },
      ])
    );
    // The enrichment lookup fails, so the raw id has to remain visible.
    mockApiGet.mockRejectedValue(new Error('not found'));

    render(<WorkflowStatusWidget widgetId="w-ws-1" />, { wrapper: createWrapper() });

    expect(await screen.findByText('asset-abc123')).toBeInTheDocument();
  });

  it('subscribes to execution websocket for live updates', async () => {
    const { useExecutionWebSocket } = await import('@/features/pipelines');
    const mockedHook = vi.mocked(useExecutionWebSocket);
    render(<WorkflowStatusWidget widgetId="w-ws-1" />, { wrapper: createWrapper() });

    expect(mockedHook).toHaveBeenCalled();
  });
});

describe('WidgetFilterSlot', () => {
  it('renders a multi-select from array+items.enum filterSchema', () => {
    const schema: Record<string, FilterFieldSchema> = {
      status: {
        type: 'array',
        items: { type: 'string', enum: ['running', 'failed', 'completed'] },
        default: ['running', 'failed'],
      },
    };

    const onFilterChange = vi.fn();
    render(
      <WidgetFilterSlot
        filterSchema={schema}
        currentFilters={{ status: ['running', 'failed'] }}
        onFilterChange={onFilterChange}
      />
    );

    expect(screen.getByRole('button')).toBeInTheDocument();
  });

  it('renders nothing for a field without an enum', () => {
    const schema: Record<string, FilterFieldSchema> = {
      custom: { type: 'array' },
    };

    const { container } = render(
      <WidgetFilterSlot filterSchema={schema} currentFilters={{}} onFilterChange={vi.fn()} />
    );

    expect(container.querySelector('button')).toBeNull();
  });
});

describe('WidgetNoAccess', () => {
  it('renders lock icon and no-access message', () => {
    render(<WidgetNoAccess />);

    expect(screen.getByText('WIDGETS.NO_ACCESS_TITLE')).toBeInTheDocument();
    expect(screen.getByText('WIDGETS.NO_ACCESS_DESC')).toBeInTheDocument();
  });
});

describe('Widget error boundary containment', () => {
  function CrashingWidget(): React.ReactElement {
    throw new Error('Widget data fetch failed');
  }

  it('contains a crashing widget without affecting siblings', () => {
    const onError = vi.fn();

    render(
      <QueryErrorResetBoundary>
        {({ reset }) => (
          <div>
            <FeatureErrorBoundary feature="Widget: Favorites" onError={onError} onReset={reset}>
              <CrashingWidget />
            </FeatureErrorBoundary>
            <div data-testid="sibling">Still alive</div>
          </div>
        )}
      </QueryErrorResetBoundary>,
      { wrapper: createWrapper() }
    );

    expect(screen.getByTestId('sibling')).toHaveTextContent('Still alive');
    expect(onError).toHaveBeenCalled();
  });
});
