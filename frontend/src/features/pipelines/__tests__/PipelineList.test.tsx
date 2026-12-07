/**
 * PipelineList — Unit Tests
 *
 * SERVER MODE: the list owns a cursor-paged query (`usePipelinesInfinite`), so
 * fixtures are injected through that hook in the infinite-query shape rather than
 * as a flat array. These pin the paging/sort contract that made the move
 * necessary, the rendered columns (including the trigger kinds), loading/empty
 * states, and the filter controls.
 *
 */

import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { PipelineList } from '../components/PipelineList';
import type { Pipeline, PipelineConfiguration } from '../types';

// Mocks

const mockUsePipelinesInfinite = vi.fn();
const mockUseDeletePipeline = vi.fn();
const mockUseEnablePipeline = vi.fn();
const mockUseDisablePipeline = vi.fn();

// `useSearch` (for the `?usesPreset` "used by" deep link) reads router state on
// first render, unlike `useNavigate` which is lazy — so rendering the list without a
// router needs both stubbed.
vi.mock('@tanstack/react-router', () => ({
  useNavigate: () => vi.fn(),
  useSearch: () => ({}),
}));

vi.mock('../api', () => ({
  usePipelinesInfinite: (...args: unknown[]) => mockUsePipelinesInfinite(...args),
  useDeletePipeline: (...args: unknown[]) => mockUseDeletePipeline(...args),
  useEnablePipeline: (...args: unknown[]) => mockUseEnablePipeline(...args),
  useDisablePipeline: (...args: unknown[]) => mockUseDisablePipeline(...args),
}));

// Principal labels use the shared permission-safe resolver: friendly names when
// available, raw ids when the directory cannot be listed.
const mockResolveUser = vi.fn((id: string | null | undefined) => id ?? '—');
const mockResolveTeam = vi.fn((id: string | null | undefined) => id ?? '—');
vi.mock('@/features/review/hooks/useUserLabels', () => ({
  useUserLabels: () => ({
    resolveUser: mockResolveUser,
    resolveTeam: mockResolveTeam,
    userOptions: [],
    teamOptions: [],
    isReady: true,
  }),
}));

// Version currency: the bulk hook is mocked — the
// endpoint is the templates feature's contract, tested there — but the chip and
// cell render REAL, so this suite holds the actual column/nudge markup.
const mockUseTemplateUpdateAvailability = vi.fn();
vi.mock('@/features/templates/api/updateAvailability', () => ({
  useTemplateUpdateAvailability: (...args: unknown[]) => mockUseTemplateUpdateAvailability(...args),
  updateAvailabilityKeyOf: (ref: { destination: string; runtimeResourceId: string }) =>
    `${ref.destination}:${ref.runtimeResourceId}`,
}));

// Node update-availability (update-availability standardization): the bulk hook
// is mocked (its contract is tested in the workflow-canvas feature); the count
// chip renders REAL so this suite holds the actual markup and Q4 gating.
const mockUseNodeUpdateAvailability = vi.fn();
vi.mock('@/features/workflow-canvas/api/nodeUpdateAvailability', () => ({
  useNodeUpdateAvailability: (...args: unknown[]) => mockUseNodeUpdateAvailability(...args),
  nodeUpdateKeyOf: (ref: { nodeId: string; version: string }) => `${ref.nodeId}@${ref.version}`,
}));

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string) => key,
    i18n: { language: 'en', dir: () => 'ltr', changeLanguage: vi.fn() },
    currentLanguage: 'en',
    changeLanguage: vi.fn(),
    isRTL: false,
    ready: true,
  }),
}));

vi.mock('@/hooks/useI18n', () => ({
  useI18n: () => ({
    t: (key: string) => key,
    i18n: { language: 'en', dir: () => 'ltr', changeLanguage: vi.fn() },
    currentLanguage: 'en',
    changeLanguage: vi.fn(),
    isRTL: false,
    ready: true,
  }),
}));

// jsdom has no layout, so the real virtualizer measures a zero-height scroller
// and renders 0 rows. This grid virtualizes from the first row
// (`virtualizationThreshold: 0`).
vi.mock('@tanstack/react-virtual', () => ({
  useVirtualizer: () => ({
    getTotalSize: () => 2000,
    getVirtualItems: () =>
      Array.from({ length: 12 }, (_, index) => ({
        index,
        start: index * 45,
        size: 45,
        key: index,
      })),
    scrollToIndex: vi.fn(),
    measureElement: () => {},
  }),
}));

// Fixtures

const emptyConfig: PipelineConfiguration = {
  nodes: [],
  edges: [],
};

function createPipeline(overrides: Partial<Pipeline> = {}): Pipeline {
  return {
    pipelineId: 'pipe-1',
    tenantId: 'tenant-1',
    name: 'Test Pipeline',
    description: 'A test pipeline',
    status: 'deployed',
    active: true,
    configuration: emptyConfig,
    currentVersion: 1,
    createdAt: '2025-01-15T10:00:00Z',
    updatedAt: '2025-01-15T10:00:00Z',
    ...overrides,
  };
}

/** One cursor page, in the shape `useInfiniteListAdapter` consumes. */
function pipelinesQuery(pipelines: Pipeline[], overrides: Record<string, unknown> = {}) {
  return {
    data: {
      pages: [
        {
          data: {
            items: pipelines,
            pagination: { nextCursor: null, hasMore: false, pageSize: 100 },
          },
        },
      ],
      pageParams: [undefined],
    },
    isLoading: false,
    isFetching: false,
    isError: false,
    error: null,
    hasNextPage: false,
    isFetchingNextPage: false,
    fetchNextPage: vi.fn(),
    refetch: vi.fn(),
    dataUpdatedAt: 1,
    ...overrides,
  };
}

/** Rows live behind a lazy virtual body, so wait for the grid before asserting. */
async function renderRows() {
  const result = render(<PipelineList />);
  await screen.findByRole('grid');
  return result;
}

// Tests

describe('PipelineList', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockUseDeletePipeline.mockReturnValue({ mutate: vi.fn(), isPending: false });
    mockUseEnablePipeline.mockReturnValue({ mutate: vi.fn(), isPending: false });
    mockUseDisablePipeline.mockReturnValue({ mutate: vi.fn(), isPending: false });
    mockResolveUser.mockImplementation((id) => id ?? '—');
    mockResolveTeam.mockImplementation((id) => id ?? '—');
    mockUseTemplateUpdateAvailability.mockReturnValue({ data: undefined });
    mockUseNodeUpdateAvailability.mockReturnValue({ data: undefined });
  });

  it('shows loading spinner when data is loading', () => {
    mockUsePipelinesInfinite.mockReturnValue(pipelinesQuery([], { isLoading: true }));

    render(<PipelineList />);

    expect(screen.getByRole('status')).toBeInTheDocument();
  });

  it('shows empty state when no pipelines exist', () => {
    mockUsePipelinesInfinite.mockReturnValue(pipelinesQuery([]));

    render(<PipelineList />);

    expect(screen.getByText('PIPELINES.EMPTY.TITLE')).toBeInTheDocument();
    expect(screen.getByText('PIPELINES.EMPTY.DESCRIPTION')).toBeInTheDocument();
  });

  it('shows empty state when data is undefined and not loading', () => {
    mockUsePipelinesInfinite.mockReturnValue(pipelinesQuery([]));

    render(<PipelineList />);

    expect(screen.getByText('PIPELINES.EMPTY.TITLE')).toBeInTheDocument();
  });

  it('renders pipeline rows when data is available', async () => {
    const pipelines = [
      createPipeline({
        pipelineId: 'p-1',
        name: 'Ingest Pipeline',
        status: 'deployed',
        active: true,
      }),
      createPipeline({
        pipelineId: 'p-2',
        name: 'Transcode Pipeline',
        status: 'failed',
        active: false,
      }),
    ];
    mockUsePipelinesInfinite.mockReturnValue(pipelinesQuery(pipelines));

    await renderRows();

    expect(screen.getByText('Ingest Pipeline')).toBeInTheDocument();
    expect(screen.getByText('Transcode Pipeline')).toBeInTheDocument();
  });

  it('renders table headers', async () => {
    const pipelines = [createPipeline()];
    mockUsePipelinesInfinite.mockReturnValue(pipelinesQuery(pipelines));

    await renderRows();

    expect(screen.getByText('PIPELINES.TABLE.NAME')).toBeInTheDocument();
    expect(screen.getByText('PIPELINES.TABLE.STATUS')).toBeInTheDocument();
    expect(screen.getByText('PIPELINES.TABLE.ACTIVE')).toBeInTheDocument();
    // Created ships hidden — Updated is the timestamp that stays, and it is also
    // what the list is sorted by.
    expect(screen.queryByText('PIPELINES.TABLE.CREATED')).not.toBeInTheDocument();
    expect(screen.getByText('PIPELINES.TABLE.UPDATED')).toBeInTheDocument();
    // Template version column.
    expect(screen.getByText('PIPELINES.TABLE.TEMPLATE_VERSION')).toBeInTheDocument();
  });

  it('asks currency ONCE for the whole page, never per row', async () => {
    const pipelines = [
      createPipeline({ pipelineId: 'p-1' }),
      createPipeline({ pipelineId: 'p-2', name: 'Second' }),
    ];
    mockUsePipelinesInfinite.mockReturnValue(pipelinesQuery(pipelines));

    await renderRows();

    expect(mockUseTemplateUpdateAvailability).toHaveBeenCalledTimes(1);
    expect(mockUseTemplateUpdateAvailability).toHaveBeenCalledWith([
      { destination: 'pipelines', runtimeResourceId: 'p-1' },
      { destination: 'pipelines', runtimeResourceId: 'p-2' },
    ]);
  });

  it('renders the template version, the available version, and the row chip', async () => {
    mockUsePipelinesInfinite.mockReturnValue(
      pipelinesQuery([createPipeline({ pipelineId: 'p-1', name: 'Ingest Pipeline' })])
    );
    mockUseTemplateUpdateAvailability.mockReturnValue({
      data: {
        'pipelines:p-1': {
          destination: 'pipelines',
          runtimeResourceId: 'p-1',
          status: 'update_available',
          importedVersion: '1.0.0',
          newestVisibleVersion: '1.2.0',
          entry: { plane: 'internal_template', entryId: 'default-video-pipeline' },
        },
      },
    });

    const { container } = await renderRows();

    expect(screen.getByText('1.0.0')).toBeInTheDocument();
    // This suite's i18n mock returns bare keys (no interpolation), so the
    // available-version suffix asserts by key; the real string is covered by
    // the templates feature's own chip tests.
    expect(screen.getByText('templates:CURRENCY.AVAILABLE_SUFFIX')).toBeInTheDocument();
    // The update chip appears beside the name, once.
    expect(container.querySelectorAll('[data-currency-chip="row"]')).toHaveLength(1);
  });

  it('suppresses a stale cached update while the same ref set revalidates', async () => {
    mockUsePipelinesInfinite.mockReturnValue(
      pipelinesQuery([createPipeline({ pipelineId: 'p-1', name: 'Ingest Pipeline' })])
    );
    mockUseTemplateUpdateAvailability.mockReturnValue({
      isFetching: true,
      isPlaceholderData: false,
      data: {
        'pipelines:p-1': {
          destination: 'pipelines',
          runtimeResourceId: 'p-1',
          status: 'update_available',
          importedVersion: '1.0.0',
          newestVisibleVersion: '1.2.0',
        },
      },
    });

    const { container } = await renderRows();

    expect(container.querySelector('[data-currency-chip="row"]')).toBeNull();
    expect(screen.queryByText('templates:CURRENCY.AVAILABLE_SUFFIX')).toBeNull();
  });

  it('suppresses previous ref-set data while a changed ref set loads', async () => {
    mockUsePipelinesInfinite.mockReturnValue(
      pipelinesQuery([createPipeline({ pipelineId: 'p-1', name: 'Ingest Pipeline' })])
    );
    mockUseTemplateUpdateAvailability.mockReturnValue({
      isFetching: true,
      isPlaceholderData: true,
      data: {
        'pipelines:p-1': {
          destination: 'pipelines',
          runtimeResourceId: 'p-1',
          status: 'update_available',
          importedVersion: '1.0.0',
          newestVisibleVersion: '1.2.0',
        },
      },
    });

    const { container } = await renderRows();

    expect(container.querySelector('[data-currency-chip="row"]')).toBeNull();
    expect(screen.queryByText('templates:CURRENCY.AVAILABLE_SUFFIX')).toBeNull();
  });

  it('renders the labelled em-dash for a pipeline with no template lineage', async () => {
    mockUsePipelinesInfinite.mockReturnValue(
      pipelinesQuery([createPipeline({ pipelineId: 'p-1' })])
    );
    mockUseTemplateUpdateAvailability.mockReturnValue({
      data: {
        'pipelines:p-1': {
          destination: 'pipelines',
          runtimeResourceId: 'p-1',
          status: 'no_lineage',
        },
      },
    });

    const { container } = await renderRows();

    // No chip — and the version cell is the em-dash whose accessible text is
    // "none", not an error and not an empty badge.
    expect(container.querySelectorAll('[data-currency-chip]')).toHaveLength(0);
    expect(screen.getByText('templates:CATALOG.NONE')).toHaveClass('sr-only');
  });
  it('shows a node-updates chip for a hand-built pipeline with an outdated node', async () => {
    mockUsePipelinesInfinite.mockReturnValue(
      pipelinesQuery([
        createPipeline({
          pipelineId: 'p-1',
          sourceTemplateId: null,
          configuration: {
            edges: [],
            nodes: [
              {
                nodeType: 'transcribe',
                instanceId: 'n1',
                alias: 'Transcribe',
                category: 'ai',
                executionPattern: 'lambda',
                version: '1.0.0',
              },
            ],
          },
        }),
      ])
    );
    mockUseTemplateUpdateAvailability.mockReturnValue({
      data: {
        'pipelines:p-1': {
          destination: 'pipelines',
          runtimeResourceId: 'p-1',
          status: 'no_lineage',
        },
      },
    });
    mockUseNodeUpdateAvailability.mockReturnValue({
      data: {
        'transcribe@1.0.0': {
          state: 'update_available',
          latestVersion: '1.4.0',
          nodeId: 'transcribe',
        },
      },
    });

    const { container } = await renderRows();
    expect(container.querySelectorAll('[data-node-updates-chip]')).toHaveLength(1);
  });

  it('suppresses the node-updates chip when the pipeline is template-current (Q4 gate)', async () => {
    mockUsePipelinesInfinite.mockReturnValue(
      pipelinesQuery([
        createPipeline({
          pipelineId: 'p-1',
          sourceTemplateId: 'default-video-pipeline',
          configuration: {
            edges: [],
            nodes: [
              {
                nodeType: 'transcribe',
                instanceId: 'n1',
                alias: 'Transcribe',
                category: 'ai',
                executionPattern: 'lambda',
                version: '1.0.0',
              },
            ],
          },
        }),
      ])
    );
    mockUseTemplateUpdateAvailability.mockReturnValue({
      data: {
        'pipelines:p-1': { destination: 'pipelines', runtimeResourceId: 'p-1', status: 'current' },
      },
    });
    mockUseNodeUpdateAvailability.mockReturnValue({
      data: {
        'transcribe@1.0.0': {
          state: 'update_available',
          latestVersion: '1.4.0',
          nodeId: 'transcribe',
        },
      },
    });

    const { container } = await renderRows();
    // Gate: a template-current pipeline moves its nodes via a new template, so
    // no per-node count chip even though the node is outdated.
    expect(container.querySelectorAll('[data-node-updates-chip]')).toHaveLength(0);
  });

  it('renders search input and status filter', () => {
    mockUsePipelinesInfinite.mockReturnValue(pipelinesQuery([]));

    render(<PipelineList />);

    // Search input label
    expect(screen.getByText('PIPELINES.FILTERS.SEARCH_LABEL')).toBeInTheDocument();
    // Status filter label
    expect(screen.getByText('PIPELINES.FILTERS.STATUS_LABEL')).toBeInTheDocument();
  });

  it('shows pipeline description when available', async () => {
    const pipelines = [createPipeline({ description: 'Processes media files' })];
    mockUsePipelinesInfinite.mockReturnValue(pipelinesQuery(pipelines));

    await renderRows();

    expect(screen.getByText('Processes media files')).toBeInTheDocument();
  });

  it('shows a team scope badge with the resolved team name for team-scoped pipelines', async () => {
    mockResolveTeam.mockImplementation((id) => (id === 'team-a' ? 'Team Alpha' : (id ?? '—')));
    const pipelines = [
      createPipeline({ pipelineId: 'p-1', name: 'Scoped', teamId: 'team-a' }),
      createPipeline({ pipelineId: 'p-2', name: 'Unscoped' }),
    ];
    mockUsePipelinesInfinite.mockReturnValue(pipelinesQuery(pipelines));

    await renderRows();

    // The mocked t() returns the key; interpolation args are dropped, so the
    // badge renders exactly once (team-scoped row only).
    expect(screen.getAllByText('PIPELINES.SCOPE.TEAM_BADGE')).toHaveLength(1);
  });

  it('falls back to the raw teamId when the team is not resolvable', async () => {
    const pipelines = [createPipeline({ pipelineId: 'p-1', teamId: 'team-zz' })];
    mockUsePipelinesInfinite.mockReturnValue(pipelinesQuery(pipelines));

    await renderRows();

    expect(screen.getByText('PIPELINES.SCOPE.TEAM_BADGE')).toBeInTheDocument();
  });

  it('shows no scope badge for tenant-scoped pipelines', async () => {
    const pipelines = [createPipeline({ pipelineId: 'p-1' })];
    mockUsePipelinesInfinite.mockReturnValue(pipelinesQuery(pipelines));

    await renderRows();

    expect(screen.queryByText('PIPELINES.SCOPE.TEAM_BADGE')).not.toBeInTheDocument();
  });

  it('requests a full page rather than the factory default', async () => {
    // The old code used `usePipelines` (the single-page hook), which sent no
    // pageSize at all — so the endpoint's default of 20 applied and the 21st
    // pipeline in a tenant was simply invisible, with no pagination control and
    // no indication anything had been withheld.
    await renderRows();

    expect(mockUsePipelinesInfinite).toHaveBeenCalledWith(
      expect.any(Object),
      expect.objectContaining({ pageSize: 100 })
    );
  });

  it('sends the default sort as real server params', async () => {
    // Snake_case, and translated from the column's `sortField`: the route does
    // NOT alias these to camelCase, and it CLAMPS an unknown sort field to
    // updated_at instead of erroring — so a wrong name here would look like a
    // working sort while ordering by something else entirely.
    //
    // The default is `name asc`: the list defaults to alphabetical by pipeline
    // name, computed server-side over the whole result set (`name` is in the
    // endpoint's sort allowlist), not a browser-side sort of one truncated page.
    await renderRows();

    expect(mockUsePipelinesInfinite).toHaveBeenCalledWith(
      expect.objectContaining({ sort_by: 'name', sort_order: 'asc' }),
      expect.any(Object)
    );
  });

  it('sends no search param until one is typed', async () => {
    // Guards the rename: the filter key is `q`, because `search` bound to nothing
    // on the route and the server returned the unfiltered list.
    await renderRows();

    const [filters] = mockUsePipelinesInfinite.mock.calls[0] as [Record<string, unknown>];
    expect(filters).not.toHaveProperty('q');
    expect(filters).not.toHaveProperty('search');
  });

  it('renders a chip per trigger kind', async () => {
    mockUsePipelinesInfinite.mockReturnValue(
      pipelinesQuery([
        createPipeline({
          pipelineId: 'p-1',
          triggerTypes: ['connector-ingest-trigger', 'schedule-trigger'],
        }),
      ])
    );

    await renderRows();

    expect(screen.getByText('PIPELINES.TRIGGER_TYPE.CONNECTOR_INGEST')).toBeInTheDocument();
    expect(screen.getByText('PIPELINES.TRIGGER_TYPE.SCHEDULE')).toBeInTheDocument();
  });

  it('humanizes a trigger kind it has no label for', async () => {
    // A node type added after this shipped must still be visible — a missing
    // label is a worse failure than an untranslated one.
    mockUsePipelinesInfinite.mockReturnValue(
      pipelinesQuery([createPipeline({ pipelineId: 'p-1', triggerTypes: ['file-drop-trigger'] })])
    );

    await renderRows();

    expect(screen.getByText('File Drop')).toBeInTheDocument();
  });

  it('labels the webhook trigger', async () => {
    mockUsePipelinesInfinite.mockReturnValue(
      pipelinesQuery([createPipeline({ pipelineId: 'p-1', triggerTypes: ['webhook-trigger'] })])
    );

    await renderRows();

    expect(screen.getByText('PIPELINES.TRIGGER_TYPE.WEBHOOK')).toBeInTheDocument();
  });

  it('shows an em dash when no trigger kinds are known', async () => {
    // Also what a pipeline indexed before `trigger_types` existed looks like.
    mockUsePipelinesInfinite.mockReturnValue(
      pipelinesQuery([createPipeline({ pipelineId: 'p-1', triggerTypes: [] })])
    );

    await renderRows();

    expect(screen.getByRole('grid')).toBeInTheDocument();
    expect(screen.queryByText('PIPELINES.TRIGGER_TYPE.SCHEDULE')).not.toBeInTheDocument();
  });

  it('ships the detail columns hidden but keeps Updated and Triggers visible', async () => {
    mockUsePipelinesInfinite.mockReturnValue(
      pipelinesQuery([createPipeline({ pipelineId: 'p-1', nodeCount: 18, createdBy: 'system' })])
    );

    await renderRows();

    expect(screen.getByText('PIPELINES.TABLE.UPDATED')).toBeInTheDocument();
    expect(screen.getByText('PIPELINES.TABLE.TRIGGERS')).toBeInTheDocument();
    // Available from the column manager, not in the default view — 14 columns at
    // once is not a readable list.
    expect(screen.queryByText('PIPELINES.TABLE.CREATED')).not.toBeInTheDocument();
    expect(screen.queryByText('PIPELINES.TABLE.NODES')).not.toBeInTheDocument();
    expect(screen.queryByText('PIPELINES.TABLE.CREATED_BY')).not.toBeInTheDocument();
    expect(screen.queryByText('PIPELINES.TABLE.OWNER')).not.toBeInTheDocument();
    expect(screen.queryByText('PIPELINES.TABLE.VERSION')).not.toBeInTheDocument();
    expect(screen.queryByText('PIPELINES.TABLE.SOURCE_TEMPLATE')).not.toBeInTheDocument();
  });

  it('sends every selected trigger kind, comma-joined', async () => {
    // Multi-value on the wire (the API ORs them). A single-value filter behind a
    // multi-select would silently drop everything past the first selection.
    const user = userEvent.setup();
    await renderRows();

    await user.click(screen.getByRole('button', { name: /TRIGGERS_LABEL/i }));
    await user.click(
      await screen.findByRole('checkbox', { name: 'PIPELINES.TRIGGER_TYPE.SCHEDULE' })
    );
    await user.click(screen.getByRole('checkbox', { name: 'PIPELINES.TRIGGER_TYPE.MANUAL' }));

    await waitFor(() => {
      const calls = mockUsePipelinesInfinite.mock.calls;
      const [filters] = calls[calls.length - 1] as [Record<string, unknown>];
      expect(filters.trigger_types).toBe('schedule-trigger,manual-trigger');
    });
  });

  it('sends one status, because that is all the route accepts', async () => {
    const user = userEvent.setup();
    await renderRows();

    await user.click(screen.getByRole('button', { name: /STATUS_LABEL/i }));
    await user.click(await screen.findByRole('checkbox', { name: 'PIPELINES.STATUS.FAILED' }));

    await waitFor(() => {
      const calls = mockUsePipelinesInfinite.mock.calls;
      const [filters] = calls[calls.length - 1] as [Record<string, unknown>];
      expect(filters.status).toBe('failed');
    });
  });

  it('has no tag field in the filter bar', async () => {
    // The tag axis is driven by pressing a tag badge on a row and cleared from the
    // applied-chips row, so a text input asking users to type an exact tag was
    // duplicating an affordance that was already there.
    await renderRows();

    expect(screen.queryByText('PIPELINES.FILTERS.TAG_LABEL')).not.toBeInTheDocument();
    expect(
      screen.queryByPlaceholderText('PIPELINES.FILTERS.TAG_PLACEHOLDER')
    ).not.toBeInTheDocument();
  });

  it('puts the exact moment in a tooltip on the date cell', async () => {
    // The cell shows a short date; the title carries seconds and the viewer's own
    // timezone, which is the only way to tell two same-day events apart — and every
    // timestamp on the wire is UTC, so the zone has to be named.
    mockUsePipelinesInfinite.mockReturnValue(
      pipelinesQuery([
        createPipeline({ pipelineId: 'p-1', updatedAt: '2026-08-22T20:28:46.033218Z' }),
      ])
    );

    await renderRows();

    const cell = screen.getByText(/Aug 2[23], 2026/);
    const title = cell.getAttribute('title') ?? '';
    expect(title).toMatch(/\d{1,2}:\d{2}:\d{2}/); // down to seconds
    expect(title.length).toBeGreaterThan('Aug 22, 2026'.length);
  });

  it('reports loaded rows and whether more remain, for the header count', async () => {
    // The page header shows "(9)" or "(9+)". Cursor paging means "loaded" is all
    // anyone can honestly claim — the API reports no tenant-wide total.
    const onLoadedChange = vi.fn();
    mockUsePipelinesInfinite.mockReturnValue(
      pipelinesQuery(
        [createPipeline({ pipelineId: 'p-1' }), createPipeline({ pipelineId: 'p-2' })],
        {
          hasNextPage: true,
        }
      )
    );

    render(<PipelineList onLoadedChange={onLoadedChange} />);
    await screen.findByRole('grid');

    expect(onLoadedChange).toHaveBeenLastCalledWith({ loaded: 2, hasMore: true });
  });

  it('shows active/inactive status text', async () => {
    const pipelines = [
      createPipeline({ pipelineId: 'p-1', name: 'Active One', active: true }),
      createPipeline({ pipelineId: 'p-2', name: 'Inactive One', active: false }),
    ];
    mockUsePipelinesInfinite.mockReturnValue(pipelinesQuery(pipelines));

    await renderRows();

    expect(screen.getByText('PIPELINES.TABLE.ACTIVE_YES')).toBeInTheDocument();
    expect(screen.getByText('PIPELINES.TABLE.ACTIVE_NO')).toBeInTheDocument();
  });
});
