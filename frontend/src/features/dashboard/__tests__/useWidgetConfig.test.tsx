/**
 * useWidgetConfig — Config Resolution Tests
 *
 * Verifies that widget config resolves from server defaultConfig, filter-schema
 * defaults, top-level widget.config (status, maxItems, assetType), nested
 * filter overrides, and session overrides in the correct precedence order.
 *
 * Uses real widget instances instead of mocking getFilter.
 */

import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, renderHook, screen } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { ReactNode } from 'react';

// Mocks

vi.mock('@/utils/logger', () => ({
  logger: { debug: vi.fn(), info: vi.fn(), warn: vi.fn(), error: vi.fn() },
}));

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, opts?: Record<string, unknown>) => {
      if (opts?.defaultValue) return opts.defaultValue as string;
      return key;
    },
  }),
}));

vi.mock('@tanstack/react-router', () => ({
  useNavigate: () => vi.fn(),
}));

// Widget-facing pipeline modules (WorkflowStatusWidget render test)
const { mockApiGet } = vi.hoisted(() => ({ mockApiGet: vi.fn() }));

vi.mock('@/shared/api', () => ({
  api: { get: mockApiGet },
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

const { mockUseExecutionsInfinite } = vi.hoisted(() => ({
  mockUseExecutionsInfinite: vi.fn(),
}));

vi.mock('@/features/pipelines/api/executions', () => ({
  executionKeys: {
    all: ['executions'],
    lists: () => ['executions', 'list'],
  },
  useExecutionsInfinite: mockUseExecutionsInfinite,
}));

vi.mock('@/features/pipelines/components/execution-columns', () => ({
  formatDuration: (s?: number) => (s != null ? `${s}s` : '—'),
}));

vi.mock('@/shared/utils/format', () => ({
  formatDateTime: (d: string) => d,
}));

// eslint-disable-next-line @typescript-eslint/no-explicit-any
const mockSessionFilters = vi.fn((): any => ({}));
// eslint-disable-next-line @typescript-eslint/no-explicit-any
const mockDraft = vi.fn((): any => null);

vi.mock('../store/dashboardStore', () => ({
  useWidgetFilters: () => mockSessionFilters(),
  useDraft: () => mockDraft(),
}));

// eslint-disable-next-line @typescript-eslint/no-explicit-any
const mockActiveDashboard = vi.fn((): any => ({ data: undefined }));
// eslint-disable-next-line @typescript-eslint/no-explicit-any
const mockDefinitions = vi.fn((): any => ({ data: undefined }));

vi.mock('../api', () => ({
  useActiveDashboard: () => mockActiveDashboard(),
  useWidgetDefinitions: () => mockDefinitions(),
}));

// Imports (after mocks)

import { useWidgetConfig } from '../hooks/useWidgetConfig';
import { WorkflowStatusWidget } from '../components/widgets/WorkflowStatusWidget';

// Helpers

function createWrapper() {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return function Wrapper({ children }: { children: ReactNode }) {
    return <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>;
  };
}

// Tests

describe('useWidgetConfig — config resolution precedence (Comment 4)', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockSessionFilters.mockReturnValue({});
    mockDraft.mockReturnValue(null);
  });

  it('resolves maxItems from server defaultConfig when widget has no config', () => {
    mockActiveDashboard.mockReturnValue({
      data: {
        dashboardId: 'dash-1',
        widgets: [{ id: 'w-wf', type: 'workflow-status' }],
        layouts: { lg: [], md: [], sm: [] },
      },
    });
    mockDefinitions.mockReturnValue({
      data: [
        {
          type: 'workflow-status',
          filterSchema: {
            type: 'object',
            properties: {
              status: { type: 'array', items: { type: 'string', enum: ['running', 'failed'] } },
            },
          },
          defaultConfig: { maxItems: 10, status: ['running', 'failed'] },
        },
      ],
    });

    const { result } = renderHook(() => useWidgetConfig('w-wf'), { wrapper: createWrapper() });

    expect(result.current.getFilter('maxItems')).toBe(10);
    expect(result.current.getFilter('status')).toEqual(['running', 'failed']);
  });

  it('widget.config overrides defaultConfig', () => {
    mockActiveDashboard.mockReturnValue({
      data: {
        dashboardId: 'dash-1',
        widgets: [
          {
            id: 'w-wf',
            type: 'workflow-status',
            config: { maxItems: 5, status: ['completed'] },
          },
        ],
        layouts: { lg: [], md: [], sm: [] },
      },
    });
    mockDefinitions.mockReturnValue({
      data: [
        {
          type: 'workflow-status',
          filterSchema: {
            type: 'object',
            properties: {
              status: {
                type: 'array',
                items: { type: 'string', enum: ['running', 'failed', 'completed'] },
              },
            },
          },
          defaultConfig: { maxItems: 10, status: ['running', 'failed'] },
        },
      ],
    });

    const { result } = renderHook(() => useWidgetConfig('w-wf'), { wrapper: createWrapper() });

    expect(result.current.getFilter('maxItems')).toBe(5);
    expect(result.current.getFilter('status')).toEqual(['completed']);
  });

  it('nested config.filters override top-level config keys', () => {
    mockActiveDashboard.mockReturnValue({
      data: {
        dashboardId: 'dash-1',
        widgets: [
          {
            id: 'w-ra',
            type: 'recent-assets',
            config: {
              maxItems: 15,
              assetType: 'video',
              filters: { assetType: 'image' },
            },
          },
        ],
        layouts: { lg: [], md: [], sm: [] },
      },
    });
    mockDefinitions.mockReturnValue({
      data: [
        {
          type: 'recent-assets',
          filterSchema: {
            type: 'object',
            properties: { assetType: { type: 'string', enum: ['video', 'image', 'audio'] } },
          },
          defaultConfig: { maxItems: 20 },
        },
      ],
    });

    const { result } = renderHook(() => useWidgetConfig('w-ra'), { wrapper: createWrapper() });

    // filters.assetType overrides top-level config.assetType
    expect(result.current.getFilter('assetType')).toBe('image');
    // maxItems from top-level config
    expect(result.current.getFilter('maxItems')).toBe(15);
  });

  it('session filters have highest priority', () => {
    mockActiveDashboard.mockReturnValue({
      data: {
        dashboardId: 'dash-1',
        widgets: [{ id: 'w-wf', type: 'workflow-status', config: { status: ['running'] } }],
        layouts: { lg: [], md: [], sm: [] },
      },
    });
    mockDefinitions.mockReturnValue({
      data: [
        {
          type: 'workflow-status',
          filterSchema: {},
          defaultConfig: { maxItems: 10 },
        },
      ],
    });
    mockSessionFilters.mockReturnValue({
      'w-wf': { status: ['failed', 'completed'] },
    });

    const { result } = renderHook(() => useWidgetConfig('w-wf'), { wrapper: createWrapper() });

    expect(result.current.getFilter('status')).toEqual(['failed', 'completed']);
  });

  it('resolves assetType from widget config for RecentAssetsWidget', () => {
    mockActiveDashboard.mockReturnValue({
      data: {
        dashboardId: 'dash-1',
        widgets: [
          { id: 'w-ra', type: 'recent-assets', config: { maxItems: 8, assetType: 'audio' } },
        ],
        layouts: { lg: [], md: [], sm: [] },
      },
    });
    mockDefinitions.mockReturnValue({
      data: [
        {
          type: 'recent-assets',
          filterSchema: {
            type: 'object',
            properties: { assetType: { type: 'string', enum: ['video', 'image', 'audio'] } },
          },
          defaultConfig: { maxItems: 20 },
        },
      ],
    });

    const { result } = renderHook(() => useWidgetConfig('w-ra'), { wrapper: createWrapper() });

    expect(result.current.getFilter('assetType')).toBe('audio');
    expect(result.current.getFilter('maxItems')).toBe(8);
  });

  it('uses filterSchema defaults when no widget config is set', () => {
    mockActiveDashboard.mockReturnValue({
      data: {
        dashboardId: 'dash-1',
        widgets: [{ id: 'w-wf', type: 'workflow-status' }],
        layouts: { lg: [], md: [], sm: [] },
      },
    });
    mockDefinitions.mockReturnValue({
      data: [
        {
          type: 'workflow-status',
          filterSchema: {
            type: 'object',
            properties: {
              status: {
                type: 'array',
                items: { type: 'string', enum: ['running', 'failed', 'completed'] },
                default: ['running', 'failed'],
              },
            },
          },
          defaultConfig: { maxItems: 10 },
        },
      ],
    });

    const { result } = renderHook(() => useWidgetConfig('w-wf'), { wrapper: createWrapper() });

    expect(result.current.getFilter('status')).toEqual(['running', 'failed']);
    expect(result.current.getFilter('maxItems')).toBe(10);
  });
});

// Tests: WorkflowStatusWidget honors persisted config.filters.status end-to-end
// (real useWidgetConfig — no getFilter mocking)

describe('WorkflowStatusWidget — persisted config.filters.status', () => {
  const executionsByStatus: Record<string, Array<Record<string, unknown>>> = {
    succeeded: [
      {
        executionId: 'exec-succeeded',
        pipelineId: 'pipe-1',
        pipelineName: 'Succeeded Pipeline',
        status: 'succeeded',
        startTime: '2026-07-18T10:00:00Z',
        durationSeconds: 120,
      },
    ],
    running: [
      {
        executionId: 'exec-running',
        pipelineId: 'pipe-2',
        pipelineName: 'Running Pipeline',
        status: 'running',
        startTime: '2026-07-18T09:00:00Z',
        durationSeconds: 45,
      },
    ],
    failed: [
      {
        executionId: 'exec-failed',
        pipelineId: 'pipe-3',
        pipelineName: 'Failed Pipeline',
        status: 'failed',
        startTime: '2026-07-18T08:00:00Z',
        durationSeconds: 30,
      },
    ],
  };

  beforeEach(() => {
    vi.clearAllMocks();
    mockSessionFilters.mockReturnValue({});
    mockDraft.mockReturnValue(null);
    // Stand in for the server-side `status` filter on the executions list.
    mockUseExecutionsInfinite.mockImplementation((filters?: { status?: string }) => {
      const status = filters?.status;
      const items = status
        ? (executionsByStatus[status] ?? [])
        : Object.values(executionsByStatus).flat();
      return {
        data: { pages: [{ data: { items, pagination: { nextCursor: null, hasMore: false } } }] },
        dataUpdatedAt: 1,
        isLoading: false,
        isFetchingNextPage: false,
        hasNextPage: false,
        isError: false,
        fetchNextPage: vi.fn(),
        refetch: vi.fn(),
      };
    });
  });

  it('honors config.filters.status from a real active-dashboard widget instance', async () => {
    mockActiveDashboard.mockReturnValue({
      data: {
        dashboardId: 'dash-1',
        widgets: [
          {
            id: 'w-wf',
            type: 'workflow-status',
            config: { maxItems: 10, filters: { status: ['succeeded'] } },
          },
        ],
        layouts: { lg: [], md: [], sm: [] },
      },
    });
    mockDefinitions.mockReturnValue({
      data: [
        {
          type: 'workflow-status',
          filterSchema: {
            type: 'object',
            properties: {
              status: {
                type: 'array',
                items: { type: 'string', enum: ['running', 'succeeded', 'failed'] },
              },
            },
          },
          defaultConfig: { maxItems: 10, status: ['running', 'failed'] },
        },
      ],
    });

    render(<WorkflowStatusWidget widgetId="w-wf" />, { wrapper: createWrapper() });

    // Only the configured status is shown — the defaultConfig statuses are not
    expect(await screen.findByText('Succeeded Pipeline')).toBeInTheDocument();
    expect(screen.queryByText('Running Pipeline')).not.toBeInTheDocument();
    expect(screen.queryByText('Failed Pipeline')).not.toBeInTheDocument();

    // …and only that status was requested from the server, with the configured
    // page size.
    const calls = mockUseExecutionsInfinite.mock.calls;
    const [filters, options] = calls[calls.length - 1] as [
      Record<string, unknown>,
      Record<string, unknown>,
    ];
    expect(filters).toMatchObject({ status: 'succeeded' });
    expect(options).toMatchObject({ pageSize: 10 });
  });
});
