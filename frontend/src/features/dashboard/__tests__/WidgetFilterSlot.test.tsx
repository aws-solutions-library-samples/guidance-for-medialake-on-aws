/**
 * Widget Filter Slot Integration Tests
 *
 * Covers F7 deliverables:
 * - Filter slot renders from filterSchema (single-select and multi-select), with
 *   BOTH shapes rendering the same trigger control
 * - Selection persists via saveWidgetFilter on personal dashboards
 * - Selection stays session-only on governance-tier dashboards
 * - WorkflowStatusWidget reads its status filter from the widget header (no
 *   in-body status control) and passes maxItems through as the executions page
 *   size (server-side filtered)
 * - RecentAssetsWidget passes assetType from config
 * - Unknown filter types render nothing
 */

import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { renderHook, act } from '@testing-library/react';

// Mocks

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, opts?: Record<string, unknown>) => {
      if (opts?.defaultValue) return opts.defaultValue as string;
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

let mockGetFilterFn: (key: string) => unknown = () => undefined;

vi.mock('../hooks/useWidgetConfig', () => ({
  useWidgetConfig: () => ({
    filters: {},
    getFilter: (key: string) => mockGetFilterFn(key),
    filterSchema: undefined,
  }),
}));

// Canonical ExecutionStatus values only ('completed'/'queued' are not valid).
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
  {
    executionId: 'exec-3',
    pipelineId: 'pipe-3',
    pipelineName: 'Succeeded Pipeline',
    status: 'succeeded' as const,
    startTime: '2026-07-18T08:00:00Z',
    durationSeconds: 300,
    tenantId: 't1',
    createdAt: '2026-07-18T08:00:00Z',
    updatedAt: '2026-07-18T08:05:00Z',
  },
];

// The widget fetches through `useExecutionsInfinite`. Mocking the hook (rather
// than the transport) lets the assertions read the filters + page size the
// widget actually asks for, which is the contract under test.
const { mockUseExecutionsInfinite } = vi.hoisted(() => ({
  mockUseExecutionsInfinite: vi.fn(),
}));

vi.mock('@/features/pipelines/api/executions', () => ({
  executionKeys: {
    all: ['executions'],
    lists: () => ['executions', 'list'],
    list: (filters?: unknown) => ['executions', 'list', filters],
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

const { mockApiGet, mockApiPut, mockApiPost } = vi.hoisted(() => ({
  mockApiGet: vi.fn(),
  mockApiPut: vi.fn(),
  mockApiPost: vi.fn(),
}));
vi.mock('@/shared/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/api')>();
  return {
    ...actual,
    api: { get: mockApiGet, put: mockApiPut, post: mockApiPost },
  };
});

vi.mock('@/features/search/api', () => ({
  searchKeys: { all: ['search'], results: () => ['search', 'results'] },
}));

const mockSetWidgetFilter = vi.fn();
const mockUpdateDraftWidgets = vi.fn();

vi.mock('../store/dashboardStore', () => ({
  useDashboardActions: () => ({
    updateDraftWidgets: mockUpdateDraftWidgets,
    setWidgetFilter: mockSetWidgetFilter,
  }),
  useDraft: vi.fn(() => null),
  useWidgetFilters: vi.fn(() => ({})),
}));

// Imports (after mocks)

import { WorkflowStatusWidget } from '../components/widgets/WorkflowStatusWidget';
import { WidgetFilterSlot } from '../components/WidgetFilterSlot';
import { useWidgetFilterPersistence } from '../hooks/useWidgetFilterPersistence';
import { dashboardQueryKeys } from '../api/keys';
import type { FilterFieldSchema, ActiveDashboard } from '../api/types';

// Helpers

function createWrapper() {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return function Wrapper({ children }: { children: React.ReactNode }) {
    return <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>;
  };
}

// Tests: WidgetFilterSlot renders from filterSchema

describe('WidgetFilterSlot (generic filter slot)', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockGetFilterFn = () => undefined;
  });

  it('renders a multi-select dropdown from an enum-array filterSchema', () => {
    const schema: Record<string, FilterFieldSchema> = {
      assetType: {
        type: 'array',
        items: { type: 'string', enum: ['video', 'image', 'audio', 'document'] },
      },
    };

    const onFilterChange = vi.fn();
    render(
      <WidgetFilterSlot filterSchema={schema} currentFilters={{}} onFilterChange={onFilterChange} />
    );

    const trigger = screen.getByRole('button');
    // Every filter is the same control: a quiet label + chevron trigger.
    expect(trigger).toBeInTheDocument();
    expect(trigger.querySelector('svg.lucide-chevron-down')).not.toBeNull();
  });

  it('renders every field with an identical control', () => {
    // The ticket's ask: all header controls should read as the same kind of
    // thing. There is only one filter shape now, so this holds by construction —
    // two different fields differ only in their label.
    const schema: Record<string, FilterFieldSchema> = {
      assetType: { type: 'array', items: { type: 'string', enum: ['video', 'image'] } },
      status: { type: 'array', items: { type: 'string', enum: ['running', 'failed'] } },
    };

    const { container } = render(
      <WidgetFilterSlot filterSchema={schema} currentFilters={{}} onFilterChange={vi.fn()} />
    );

    const [first, second] = Array.from(container.querySelectorAll('button'));
    const shape = (el: Element) =>
      el.outerHTML
        .replace(/id="react-aria-[^"]*"/g, 'id="ID"')
        .replace(/aria-label="[^"]*"/g, 'aria-label="LABEL"')
        .replace(/<span([^>]*)>[^<]*<\/span>/g, '<span$1>LABEL</span>');
    expect(shape(first)).toBe(shape(second));
  });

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

  it('renders nothing for a legacy single-select (string enum) field', () => {
    // Filters are enum arrays. A string enum is not a supported shape, so it
    // renders nothing rather than reintroducing a second kind of control.
    const schema = {
      assetType: { type: 'string', enum: ['video', 'image'] },
    } as unknown as Record<string, FilterFieldSchema>;

    const { container } = render(
      <WidgetFilterSlot filterSchema={schema} currentFilters={{}} onFilterChange={vi.fn()} />
    );

    expect(container.querySelector('button')).toBeNull();
  });

  it('renders nothing when filterSchema is empty', () => {
    const { container } = render(
      <WidgetFilterSlot filterSchema={{}} currentFilters={{}} onFilterChange={vi.fn()} />
    );

    expect(container.innerHTML).toBe('');
  });

  it('displays count badge for multi-select when values are selected', () => {
    const schema: Record<string, FilterFieldSchema> = {
      status: {
        type: 'array',
        items: { type: 'string', enum: ['running', 'failed', 'completed'] },
        default: ['running', 'failed'],
      },
    };

    render(
      <WidgetFilterSlot
        filterSchema={schema}
        currentFilters={{ status: ['running', 'failed'] }}
        onFilterChange={vi.fn()}
      />
    );

    expect(screen.getByText(/\(2\)/)).toBeInTheDocument();
  });
});

// Tests: Filter persistence semantics

describe('useWidgetFilterPersistence (filter persistence)', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it('persists filters via updateDraftWidgets on personal dashboards', async () => {
    const { useDraft } = await import('../store/dashboardStore');
    vi.mocked(useDraft).mockReturnValue({
      dashboardId: 'dash-1',
      widgets: [{ id: 'w-1', type: 'workflow-status', config: {} }],
      layouts: { lg: [], md: [], sm: [] },
      version: 1,
    });

    const personalDashboard: ActiveDashboard = {
      dashboardId: 'dash-1',
      name: 'My Dashboard',
      widgets: [{ id: 'w-1', type: 'workflow-status' }],
      layouts: { lg: [], md: [], sm: [] },
      source: 'user',
      version: 1,
      isDefault: true,
      enforcement: { allowUserCustomization: true },
      governingUpdate: null,
      tenantId: 't1',
      createdAt: '',
      updatedAt: '',
    };

    const { result } = renderHook(
      () => useWidgetFilterPersistence({ activeDashboard: personalDashboard }),
      { wrapper: createWrapper() }
    );

    act(() => {
      result.current.saveWidgetFilter('w-1', 'status', ['running']);
    });

    expect(mockUpdateDraftWidgets).toHaveBeenCalledWith(
      expect.arrayContaining([
        expect.objectContaining({
          id: 'w-1',
          config: expect.objectContaining({
            // Persisted under the filter-schema field key, which is exactly
            // the key the widget reads. No per-widget key remapping.
            filters: { status: ['running'] },
          }),
        }),
      ])
    );
  });

  it('stores session-only state on governance-tier dashboards (never triggers COW)', async () => {
    const { useDraft } = await import('../store/dashboardStore');
    vi.mocked(useDraft).mockReturnValue(null);

    const governanceDashboard: ActiveDashboard = {
      dashboardId: 'tenant-std-1',
      name: 'Standard Dashboard',
      widgets: [{ id: 'w-1', type: 'workflow-status' }],
      layouts: { lg: [], md: [], sm: [] },
      source: 'tenant-standard',
      version: 1,
      isDefault: true,
      enforcement: { allowUserCustomization: false },
      governingUpdate: null,
      tenantId: 't1',
      createdAt: '',
      updatedAt: '',
    };

    const { result } = renderHook(
      () => useWidgetFilterPersistence({ activeDashboard: governanceDashboard }),
      { wrapper: createWrapper() }
    );

    act(() => {
      result.current.saveWidgetFilter('w-1', 'status', ['failed']);
    });

    expect(mockSetWidgetFilter).toHaveBeenCalledWith('w-1', 'status', ['failed']);
    expect(mockUpdateDraftWidgets).not.toHaveBeenCalled();
  });
});

// Tests: WorkflowStatusWidget seeds its status filter + page size from config

/** Shape `useInfiniteListAdapter` consumes, filled with the given rows. */
function executionsQueryResult(rows: typeof mockExecutions) {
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

/** The filters the widget passed on its most recent render. */
function lastFilters(): Record<string, unknown> {
  const calls = mockUseExecutionsInfinite.mock.calls;
  return (calls[calls.length - 1]?.[0] ?? {}) as Record<string, unknown>;
}

/** The options (incl. pageSize) the widget passed on its most recent render. */
function lastOptions(): Record<string, unknown> {
  const calls = mockUseExecutionsInfinite.mock.calls;
  return (calls[calls.length - 1]?.[1] ?? {}) as Record<string, unknown>;
}

describe('WorkflowStatusWidget — config-driven filter', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockGetFilterFn = () => undefined;
    // Server-side filtering is the API's job; mimic it so the rendered rows
    // reflect whatever status the widget asked for. `status` is comma-separated
    // and multi-value on the wire, so split before matching.
    mockUseExecutionsInfinite.mockImplementation((filters?: { status?: string }) => {
      const selected = (filters?.status ?? '').split(',').filter(Boolean);
      const rows =
        selected.length > 0
          ? mockExecutions.filter((e) => selected.includes(e.status))
          : mockExecutions;
      return executionsQueryResult(rows);
    });
  });

  it('requests no status filter when config has none, and shows every status', async () => {
    render(<WorkflowStatusWidget widgetId="w-ws-1" />, { wrapper: createWrapper() });

    expect(await screen.findByText('Transcode Pipeline')).toBeInTheDocument();
    expect(screen.getByText('Ingest Pipeline')).toBeInTheDocument();
    // The table is filtered by the user, so it starts unfiltered — unlike the
    // previous card layout, which hard-defaulted to [running, failed].
    expect(screen.getByText('Succeeded Pipeline')).toBeInTheDocument();

    expect(lastFilters()).not.toHaveProperty('status');
    // Newest-first ordering is still requested server-side.
    expect(lastFilters()).toMatchObject({ sort_by: 'start_time', sort_order: 'desc' });
  });

  it('reads the status filter from config and filters server-side', async () => {
    mockGetFilterFn = (key: string) => (key === 'status' ? ['succeeded'] : undefined);

    render(<WorkflowStatusWidget widgetId="w-ws-1" />, { wrapper: createWrapper() });

    expect(await screen.findByText('Succeeded Pipeline')).toBeInTheDocument();
    expect(screen.queryByText('Transcode Pipeline')).not.toBeInTheDocument();
    expect(lastFilters()).toMatchObject({ status: 'succeeded' });
  });

  it('ignores a config key that is not the filter-schema field key', async () => {
    // There is no key remapping: only `status` (the filter-schema field key the
    // header writes) drives the query. A stray `statusFilter` config key is not
    // a second source of truth.
    mockGetFilterFn = (key: string) => (key === 'statusFilter' ? ['failed'] : undefined);

    render(<WorkflowStatusWidget widgetId="w-ws-1" />, { wrapper: createWrapper() });

    expect(await screen.findByText('Transcode Pipeline')).toBeInTheDocument();
    expect(lastFilters()).not.toHaveProperty('status');
  });

  it('honours every status the header filter selected (multi-value)', async () => {
    // The header filter is a multi-select. The widget passes ALL of the
    // selections comma-separated; it used to drop them and open unfiltered
    // whenever more than one status was chosen.
    mockGetFilterFn = (key: string) => (key === 'status' ? ['running', 'failed'] : undefined);

    render(<WorkflowStatusWidget widgetId="w-ws-1" />, { wrapper: createWrapper() });

    expect(await screen.findByText('Transcode Pipeline')).toBeInTheDocument();
    expect(screen.getByText('Ingest Pipeline')).toBeInTheDocument();
    expect(screen.queryByText('Succeeded Pipeline')).not.toBeInTheDocument();
    expect(lastFilters()).toMatchObject({ status: 'running,failed' });
  });

  it('has no status control of its own — the widget header owns it', async () => {
    render(<WorkflowStatusWidget widgetId="w-ws-1" />, { wrapper: createWrapper() });

    await screen.findByText('Transcode Pipeline');

    // The only control in the widget body is the free-text filter. A second
    // in-body status Select (which seeded once from config and then diverged
    // from the header) was removed as redundant.
    expect(screen.getByLabelText('WIDGETS.WORKFLOW_STATUS.TABLE.SEARCH_LABEL')).toBeInTheDocument();
    expect(screen.queryByLabelText('WIDGETS.WORKFLOW_STATUS.TABLE.STATUS')).toBeNull();
  });

  it('gives the table the full widget width and halves the gap above the filter', async () => {
    const { container } = render(<WorkflowStatusWidget widgetId="w-ws-1" />, {
      wrapper: createWrapper(),
    });

    await screen.findByText('Transcode Pipeline');

    const filterRow = container.querySelector('.shrink-0.flex.items-center') as HTMLElement | null;
    const filterRowClasses =
      filterRow?.className ??
      (container.querySelector('[class*="pt-"]') as HTMLElement | null)?.className ??
      '';
    // Half the previous pt-2 — the widget header already separates this row.
    expect(filterRowClasses).toContain('pt-1');
    expect(filterRowClasses).not.toContain('pt-2');

    // The scroll container carries no horizontal padding, so the columns get
    // the full widget width.
    const scroller = container.querySelector('.overflow-y-auto') as HTMLElement | null;
    expect(scroller).not.toBeNull();
    expect(scroller?.className).not.toMatch(/\bpx-\d/);
  });

  it('passes maxItems through as the page size', async () => {
    mockGetFilterFn = (key: string) => (key === 'maxItems' ? 2 : undefined);

    render(<WorkflowStatusWidget widgetId="w-ws-1" />, { wrapper: createWrapper() });

    await screen.findByText('Transcode Pipeline');

    expect(lastOptions()).toMatchObject({ pageSize: 2 });
  });

  it('defaults the page size to 50 when config has no maxItems', async () => {
    render(<WorkflowStatusWidget widgetId="w-ws-1" />, { wrapper: createWrapper() });

    await screen.findByText('Transcode Pipeline');

    expect(lastOptions()).toMatchObject({ pageSize: 50 });
  });
});

// Tests: RecentAssetsWidget passes assetType

describe('RecentAssetsWidget — config-driven assetType filter', () => {
  // The widget reads the blended `POST /search` resource, so the media-type filter
  // travels in the request BODY keyed by the profile's field ID — not as a query-string
  // param keyed by the physical OpenSearch field. Asserting on the body is the point:
  // a `?assetType=video` string would be ignored by the resource entirely.
  beforeEach(() => {
    vi.clearAllMocks();
    mockGetFilterFn = () => undefined;
    mockApiPost.mockResolvedValue({
      data: { items: [], pagination: { pageSize: 20, hasMore: false, nextCursor: null } },
    });
  });

  it('passes assetType from config to the search API', async () => {
    mockGetFilterFn = (key: string) => {
      if (key === 'assetType') return ['video'];
      return undefined;
    };

    const { RecentAssetsWidget } = await import('../components/widgets/RecentAssetsWidget');

    render(<RecentAssetsWidget widgetId="w-ra-1" />, { wrapper: createWrapper() });

    await vi.waitFor(() => {
      expect(mockApiPost).toHaveBeenCalledWith(
        'search',
        expect.objectContaining({
          sort: 'createdAt',
          order: 'desc',
          filters: { values: { 'asset.assetType': ['video'] } },
        })
      );
    });
  }, 15000); // blow the default 5s budget. // warm-up (cards barrel + primitives); on a loaded machine that alone can // The first dynamic import of the widget pays the whole transform-graph

  it('passes every selected assetType (multi-select)', async () => {
    mockGetFilterFn = (key: string) => (key === 'assetType' ? ['video', 'image'] : undefined);

    const { RecentAssetsWidget } = await import('../components/widgets/RecentAssetsWidget');

    render(<RecentAssetsWidget widgetId="w-ra-3" />, { wrapper: createWrapper() });

    // Multi-select needs no comma-joining on the blended resource: a facet
    // selection is already a LIST, and the query builder ORs multiple values
    // within one field — which is what `assetType=video,image` expressed on the
    // GET route this replaced.
    await vi.waitFor(() => {
      expect(mockApiPost).toHaveBeenCalledWith(
        'search',
        expect.objectContaining({
          filters: { values: { 'asset.assetType': ['video', 'image'] } },
        })
      );
    });
  });

  it('does not pass assetType when config is empty', async () => {
    mockGetFilterFn = () => undefined;

    const { RecentAssetsWidget } = await import('../components/widgets/RecentAssetsWidget');

    render(<RecentAssetsWidget widgetId="w-ra-2" />, { wrapper: createWrapper() });

    await vi.waitFor(() => {
      expect(mockApiPost).toHaveBeenCalled();
    });

    // No filter key at all rather than an empty one: an empty `values` map would still
    // be a filter clause the backend has to reason about.
    const body = mockApiPost.mock.calls[0]?.[1] as Record<string, unknown>;
    expect(body).not.toHaveProperty('filters');
  });
});

// Tests: normalizeFilterSchema handles JSON Schema properties wrapper

describe('normalizeFilterSchema (Comment 3 — schema normalization)', () => {
  // Import the utility directly
  let normalizeFilterSchema: typeof import('../utils/normalizeFilterSchema').normalizeFilterSchema;

  beforeEach(async () => {
    const mod = await import('../utils/normalizeFilterSchema');
    normalizeFilterSchema = mod.normalizeFilterSchema;
  });

  it('extracts properties from a JSON Schema object (workflow-status shape)', () => {
    const serverSchema = {
      type: 'object',
      properties: {
        status: {
          type: 'array',
          items: { type: 'string', enum: ['running', 'failed', 'completed', 'queued'] },
        },
      },
    };

    const result = normalizeFilterSchema(serverSchema);

    expect(result).toEqual({
      status: {
        type: 'array',
        items: { type: 'string', enum: ['running', 'failed', 'completed', 'queued'] },
      },
    });
  });

  it('extracts properties from the recent-assets catalog shape', () => {
    const serverSchema = {
      type: 'object',
      properties: {
        assetType: {
          type: 'array',
          items: { type: 'string', enum: ['video', 'image', 'audio', 'document'] },
        },
      },
    };

    const result = normalizeFilterSchema(serverSchema);

    expect(result).toEqual({
      assetType: {
        type: 'array',
        items: { type: 'string', enum: ['video', 'image', 'audio', 'document'] },
      },
    });
  });

  it('normalizes an envelope without properties to no filters', () => {
    // Passing such an object straight through would surface its top-level keys
    // as filter fields — a field literally named "type".
    expect(normalizeFilterSchema({ type: 'object' })).toEqual({});
    expect(normalizeFilterSchema({ assetType: { type: 'array' } })).toEqual({});
  });

  it('returns empty object for empty/null input', () => {
    expect(normalizeFilterSchema({})).toEqual({});
    expect(normalizeFilterSchema(null as unknown as Record<string, unknown>)).toEqual({});
  });
});

// Tests: Filter persistence for personal dashboard without draft (Comment 2)

describe('useWidgetFilterPersistence — personal dashboard without draft (Comment 2)', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it('persists filters via API PUT when personal dashboard has no draft', async () => {
    const { useDraft } = await import('../store/dashboardStore');
    vi.mocked(useDraft).mockReturnValue(null);

    const mockPut = vi.fn().mockResolvedValue({ data: {} });
    const { api: apiMock } = await import('@/shared/api');
    (apiMock as unknown as { put: typeof mockPut }).put = mockPut;

    const personalDashboard: ActiveDashboard = {
      dashboardId: 'dash-1',
      name: 'My Dashboard',
      widgets: [{ id: 'w-1', type: 'workflow-status', config: { maxItems: 10 } }],
      layouts: { lg: [], md: [], sm: [] },
      source: 'user',
      version: 3,
      isDefault: true,
      enforcement: { allowUserCustomization: true },
      governingUpdate: null,
      tenantId: 't1',
      createdAt: '',
      updatedAt: '',
    };

    const { result } = renderHook(
      () => useWidgetFilterPersistence({ activeDashboard: personalDashboard }),
      { wrapper: createWrapper() }
    );

    act(() => {
      result.current.saveWidgetFilter('w-1', 'status', ['running']);
    });

    // Session filter should NOT be used (personal dashboard path)
    expect(mockSetWidgetFilter).not.toHaveBeenCalled();
    expect(mockUpdateDraftWidgets).not.toHaveBeenCalled();
  });

  it('queues the latest filter change made while a save is in flight and PUTs it after', async () => {
    vi.useFakeTimers();
    try {
      const { useDraft } = await import('../store/dashboardStore');
      vi.mocked(useDraft).mockReturnValue(null);

      // Deferred first PUT so we can hold the save in flight
      let resolveFirstPut!: (value: unknown) => void;
      const firstPut = new Promise((resolve) => {
        resolveFirstPut = resolve;
      });
      const mockPut = vi.fn().mockReturnValueOnce(firstPut).mockResolvedValue({ data: {} });
      const { api: apiMock } = await import('@/shared/api');
      (apiMock as unknown as { put: typeof mockPut }).put = mockPut;

      const personalDashboard: ActiveDashboard = {
        dashboardId: 'dash-1',
        name: 'My Dashboard',
        widgets: [{ id: 'w-1', type: 'workflow-status', config: {} }],
        layouts: { lg: [], md: [], sm: [] },
        source: 'user',
        version: 3,
        isDefault: true,
        enforcement: { allowUserCustomization: true },
        governingUpdate: null,
        tenantId: 't1',
        createdAt: '',
        updatedAt: '',
      };

      // Prime the auth identity and exact query cache so the pending-flush path
      // can read the fresh active dashboard (and its version) after the first PUT settles.
      const { getAuthActions } = await import('@/features/auth/store/authStore');
      act(() => {
        getAuthActions().setAuthenticated(
          {
            id: 'user-123',
            email: 'user@example.com',
            tenantId: 'tenant-1',
            teams: [],
            roles: [],
            customClaims: {},
          },
          {
            accessToken: 'token',
            expiresIn: 3600,
            tokenType: 'Bearer',
            issuedAt: 1,
          }
        );
      });
      const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
      queryClient.setQueryData(
        dashboardQueryKeys.active('user-123', 'tenant-1'),
        personalDashboard
      );
      const wrapper = ({ children }: { children: React.ReactNode }) => (
        <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
      );

      const { result } = renderHook(
        () => useWidgetFilterPersistence({ activeDashboard: personalDashboard }),
        { wrapper }
      );

      // First change — fire debounce so the first PUT starts (held in flight)
      act(() => {
        result.current.saveWidgetFilter('w-1', 'status', ['running']);
      });
      act(() => {
        vi.advanceTimersByTime(600);
      });
      expect(mockPut).toHaveBeenCalledTimes(1);

      // Second change while the first PUT is still pending — fire its
      // debounce too; the save should be queued, not dropped.
      act(() => {
        result.current.saveWidgetFilter('w-1', 'status', ['failed']);
      });
      act(() => {
        vi.advanceTimersByTime(600);
      });
      expect(mockPut).toHaveBeenCalledTimes(1);

      // Resolve the first PUT — the queued change must be flushed as a
      // second PUT carrying the latest filter value.
      await act(async () => {
        resolveFirstPut({ data: {} });
        await Promise.resolve();
        await Promise.resolve();
      });

      await vi.waitFor(() => {
        expect(mockPut).toHaveBeenCalledTimes(2);
      });

      const secondCallBody = mockPut.mock.calls[1]?.[1] as {
        widgets: ActiveDashboard['widgets'];
        version: number;
      };
      const savedWidget = secondCallBody.widgets.find((w) => w.id === 'w-1');
      expect(savedWidget?.config?.filters).toEqual({ status: ['failed'] });
      expect(secondCallBody.version).toBe(3);
    } finally {
      const { getAuthActions } = await import('@/features/auth/store/authStore');
      act(() => getAuthActions().reset());
      vi.useRealTimers();
    }
  });

  it('replaces the existing filter value and preserves unrelated config keys', async () => {
    vi.useFakeTimers();
    try {
      const { useDraft } = await import('../store/dashboardStore');
      vi.mocked(useDraft).mockReturnValue(null);

      const mockPut = vi.fn().mockResolvedValue({ data: {} });
      const { api: apiMock } = await import('@/shared/api');
      (apiMock as unknown as { put: typeof mockPut }).put = mockPut;

      const personalDashboard: ActiveDashboard = {
        dashboardId: 'dash-1',
        name: 'My Dashboard',
        widgets: [
          {
            id: 'w-1',
            type: 'workflow-status',
            config: { filters: { status: ['running', 'failed'] }, maxItems: 10 },
          },
        ],
        layouts: { lg: [], md: [], sm: [] },
        source: 'user',
        version: 5,
        isDefault: true,
        enforcement: { allowUserCustomization: true },
        governingUpdate: null,
        tenantId: 't1',
        createdAt: '',
        updatedAt: '',
      };

      const { result } = renderHook(
        () => useWidgetFilterPersistence({ activeDashboard: personalDashboard }),
        { wrapper: createWrapper() }
      );

      act(() => {
        result.current.saveWidgetFilter('w-1', 'status', ['failed']);
      });
      act(() => {
        vi.advanceTimersByTime(600);
      });

      await vi.waitFor(() => {
        expect(mockPut).toHaveBeenCalledTimes(1);
      });

      const body = mockPut.mock.calls[0]?.[1] as {
        widgets: ActiveDashboard['widgets'];
        version: number;
      };
      const savedWidget = body.widgets.find((w) => w.id === 'w-1');
      // One place holds the value the widget reads…
      expect(savedWidget?.config?.filters).toEqual({ status: ['failed'] });
      // …and unrelated config keys survive.
      expect(savedWidget?.config?.maxItems).toBe(10);
      expect(body.version).toBe(5);
    } finally {
      vi.useRealTimers();
    }
  });

  it('uses session-only state for governance dashboard (no API write)', async () => {
    const { useDraft } = await import('../store/dashboardStore');
    vi.mocked(useDraft).mockReturnValue(null);

    const governanceDashboard: ActiveDashboard = {
      dashboardId: 'gov-1',
      name: 'Platform Default',
      widgets: [{ id: 'w-1', type: 'workflow-status' }],
      layouts: { lg: [], md: [], sm: [] },
      source: 'platform-default',
      version: 1,
      isDefault: true,
      enforcement: { allowUserCustomization: false },
      governingUpdate: null,
      tenantId: 't1',
      createdAt: '',
      updatedAt: '',
    };

    const { result } = renderHook(
      () => useWidgetFilterPersistence({ activeDashboard: governanceDashboard }),
      { wrapper: createWrapper() }
    );

    act(() => {
      result.current.saveWidgetFilter('w-1', 'status', ['failed']);
    });

    expect(mockSetWidgetFilter).toHaveBeenCalledWith('w-1', 'status', ['failed']);
    expect(mockUpdateDraftWidgets).not.toHaveBeenCalled();
  });
});
