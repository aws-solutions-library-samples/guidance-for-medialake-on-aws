import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { InfiniteData } from '@tanstack/react-query';
import type { ApiListResponse } from '@/shared/api';
import { ExecutionList } from '../ExecutionList';
import type { Execution } from '../../types';

const { mockHook, mockUseExecution, mockUseExecutionTimeline, mockUseExecutionFacets } = vi.hoisted(
  () => ({
    mockHook: vi.fn(),
    mockUseExecution: vi.fn(),
    mockUseExecutionTimeline: vi.fn(),
    mockUseExecutionFacets: vi.fn(),
  })
);
vi.mock('../../api/executions', () => ({
  useExecutionsInfinite: mockHook,
  useExecution: mockUseExecution,
  useExecutionTimeline: mockUseExecutionTimeline,
  // The run panel's own reads (as-ran definition, branch taken): nothing known here.
  useExecutionSnapshot: () => ({ data: undefined }),
  useBranchesTaken: () => new Map(),
  // Filter options come from an OpenSearch aggregation over the executions, not from
  // the loaded rows. Mocked at the post-`select` shape (keyed by axis).
  useExecutionFacets: mockUseExecutionFacets,
  // Re-drive/abort mutation hooks used by the row-action dialogs; the
  // dialogs mount (closed) with the list, so their hooks must resolve.
  useRetryExecution: () => ({ mutateAsync: vi.fn(), isPending: false }),
  useResumeExecution: () => ({ mutateAsync: vi.fn(), isPending: false }),
  useAbortExecution: () => ({ mutateAsync: vi.fn(), isPending: false }),
  useBatchRetryExecutions: () => ({ mutateAsync: vi.fn(), isPending: false }),
}));
// Live-updates hook rides the shared WS + useAuthUser; stub it to an inert
// (not-connected) state so the hub renders without a socket/auth in the test.
// Mutable so a test can assert the staleness indicator.
const liveState = {
  isConnected: false,
  status: 'connecting' as string,
  refetching: false,
  showPausedIndicator: false,
};
vi.mock('../../hooks/useExecutionWebSocket', () => ({
  useExecutionWebSocket: () => liveState,
}));
// The run panel reads its input asset's title; no query client here.
vi.mock('@/features/entities/api/assetTitles', () => ({
  useAssetTitles: () => ({}),
}));
// The detail drawer's "View on canvas" Link needs a router; stub to an anchor.
// `useSearch` backs the `?executionId=…` deep-link (no drawer open by default).
// Mutable so a test can simulate a deep link; reset to `{}` in each beforeEach.
const routerSearch = vi.hoisted(() => ({ current: {} as Record<string, unknown> }));
const mockNavigate = vi.hoisted(() => vi.fn());

vi.mock('@tanstack/react-router', () => ({
  Link: ({ children, ...props }: { children: React.ReactNode }) => <a {...props}>{children}</a>,
  useSearch: () => routerSearch.current,
  useNavigate: () => mockNavigate,
}));

// jsdom has no layout; mock the virtualizer to a fixed window so the virtualized
// body renders deterministically (windowing math is react-virtual's concern).
vi.mock('@tanstack/react-virtual', () => ({
  useVirtualizer: () => ({
    getTotalSize: () => 880,
    getVirtualItems: () =>
      Array.from({ length: 12 }, (_, i) => ({ index: i, start: i * 44, size: 44, key: i })),
    scrollToIndex: vi.fn(),
    measureElement: () => {},
  }),
}));

const fetchNextPage = vi.fn();
const refetch = vi.fn();

function makeExecution(overrides: Partial<Execution> = {}): Execution {
  return {
    id: 'e1',
    executionId: 'exec-1234567890ab',
    pipelineId: 'p1',
    pipelineName: 'Ingest Pipeline',
    status: 'succeeded',
    startTime: '2026-06-14T10:00:00Z',
    durationSeconds: 42,
    createdAt: '2026-06-14T10:00:00Z',
    ...overrides,
  } as Execution;
}

function makeQuery(executions: Execution[], hasNextPage = false) {
  const data: InfiniteData<ApiListResponse<Execution>> = {
    pages: [
      {
        data: {
          items: executions,
          pagination: { nextCursor: hasNextPage ? 'c1' : null, hasMore: hasNextPage, pageSize: 20 },
        },
      },
    ],
    pageParams: [undefined],
  };
  return {
    data,
    isLoading: false,
    isFetchingNextPage: false,
    hasNextPage,
    isError: false,
    fetchNextPage,
    refetch,
  };
}

type FacetAxes = Record<
  string,
  {
    axis: string;
    values: Array<{ value: string; count: number; label?: string }>;
    truncated: boolean;
  }
>;

/**
 * A facet response, at the shape the hook's `select` produces (keyed by axis).
 *
 * The pipeline axis carries LABELS and its values are ids, which is the distinction
 * these tests exist to protect: the id filters, the name is what a human reads.
 */
function makeFacets(over: Partial<FacetAxes> = {}) {
  const facets: FacetAxes = {
    status: {
      axis: 'status',
      values: [
        { value: 'failed', count: 2 },
        { value: 'timed_out', count: 1 },
      ],
      truncated: false,
    },
    pipeline: {
      axis: 'pipeline',
      values: [
        { value: 'p1', count: 5, label: 'Ingest Pipeline' },
        { value: 'p2', count: 3, label: 'Transcode Pipeline' },
      ],
      truncated: false,
    },
    trigger_source: {
      axis: 'trigger_source',
      values: [
        { value: 's3', count: 4 },
        { value: 'schedule', count: 1 },
      ],
      truncated: false,
    },
    environment: {
      axis: 'environment',
      values: [
        { value: 'prod', count: 4 },
        { value: 'dev', count: 1 },
      ],
      truncated: false,
    },
    ...over,
  };
  return { data: facets, isLoading: false, isError: false, isStale: false, refetch: vi.fn() };
}

describe('ExecutionList (data-grid server mode)', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockHook.mockReturnValue(makeQuery([makeExecution()]));
    // ExecutionDetail (rendered in the drawer) reads useExecution + timeline.
    mockUseExecution.mockReturnValue({ data: makeExecution(), isLoading: false });
    mockUseExecutionTimeline.mockReturnValue({ data: [], isLoading: false });
    mockUseExecutionFacets.mockReturnValue(makeFacets());
    liveState.isConnected = false;
    liveState.showPausedIndicator = false;
  });

  it('renders execution rows from the infinite query', async () => {
    render(<ExecutionList />);
    // `findBy`, not `getBy`: the list is virtualized from the first row and the
    // virtualized body is code-split, so it arrives a tick after mount.
    expect(await screen.findByRole('grid')).toBeInTheDocument();
    expect(screen.getByText('Ingest Pipeline')).toBeInTheDocument();
    // Execution ID column is hidden by default (opt-in via the column manager),
    // since its pipeline-id prefix is identical across rows.
    expect(screen.queryByText(/exec-1234567/)).toBeNull();
  });

  it('asks for 100 rows a page, so one page covers the prefetch window', async () => {
    render(<ExecutionList />);
    await screen.findByRole('grid');
    // Smaller pages sit entirely inside the virtualizer's prefetch window, so the
    // first page immediately triggers a second request — two round trips per screen.
    // 100 also equals MAX_BULK, so select-all on a fresh page lands exactly on the
    // bulk re-drive cap rather than silently past it.
    const options = mockHook.mock.calls[0]?.[1] as { pageSize?: number } | undefined;
    expect(options?.pageSize).toBe(100);
  });

  it('pages on its own, with nobody pressing Load more', async () => {
    mockHook.mockReturnValue(makeQuery([makeExecution()], true));
    render(<ExecutionList />);
    await screen.findByRole('grid');
    // No interaction at all: the virtualized body requests the next page as soon as
    // its rendered range comes within the prefetch window of the end.
    await waitFor(() => expect(fetchNextPage).toHaveBeenCalled());
  });

  it('keeps a reachable Load more for keyboard users, but collapses it', async () => {
    // Paging is driven by scrolling, so the button is not the route anyone takes —
    // it is collapsed to nothing visually. It stays in the DOM and focusable because
    // auto-loading depends on scrolling, which a keyboard-only user tabbing past the
    // body never does.
    mockHook.mockReturnValue(makeQuery([makeExecution()], true));
    render(<ExecutionList />);
    const button = await screen.findByRole('button', { name: /load more/i });
    expect(button.closest('.dg-loadmore-fallback')).not.toBeNull();
  });

  it('opens sorted newest-first, and says so on the Started header', () => {
    render(<ExecutionList />);
    // The API applies `start_time desc` whether or not we ask, so the grid seeds
    // the same order rather than starting "unsorted": a header claiming no sort
    // over newest-first rows is a false statement to assistive tech, and it made
    // the first click on Started jump to ascending — away from what was on screen.
    expect(screen.getByRole('columnheader', { name: /started/i })).toHaveAttribute(
      'aria-sort',
      'descending'
    );
    expect(mockHook).toHaveBeenLastCalledWith(
      expect.objectContaining({ sort_by: 'start_time', sort_order: 'desc' }),
      expect.objectContaining({ pageSize: expect.any(Number) })
    );
  });

  it('refetches with backend sort params when a sortable column is sorted', async () => {
    render(<ExecutionList />);
    // Status starts unsorted, so one click is ascending. It is also low-cardinality,
    // so the grid attaches the declared secondary sort (Started, newest-first) to
    // give tied rows a defined order instead of an arbitrary one.
    await userEvent.click(screen.getByRole('columnheader', { name: /status/i }));
    // 2nd arg is the query options (page size; result props stay tracked).
    expect(mockHook).toHaveBeenLastCalledWith(
      {
        sort_by: 'status',
        sort_order: 'asc',
        secondary_sort_by: 'start_time',
        secondary_sort_order: 'desc',
      },
      expect.objectContaining({ pageSize: expect.any(Number) })
    );
  });

  it('omits the secondary sort when it would duplicate the primary', async () => {
    render(<ExecutionList />);
    // Started opens descending; one click cycles to... unsorted is 3rd, so click
    // twice to land back on a Started sort (asc).
    const started = screen.getByRole('columnheader', { name: /started/i });
    await userEvent.click(started); // desc -> unsorted
    await userEvent.click(started); // unsorted -> asc
    expect(mockHook).toHaveBeenLastCalledWith(
      { sort_by: 'start_time', sort_order: 'asc' },
      expect.objectContaining({ pageSize: expect.any(Number) })
    );
  });

  it('sends no sort params once the sort is cleared, deferring to the API default', async () => {
    render(<ExecutionList />);
    // 3-state cycle: seeded descending -> cleared.
    await userEvent.click(screen.getByRole('columnheader', { name: /started/i }));
    expect(mockHook).toHaveBeenLastCalledWith(
      {},
      expect.objectContaining({ pageSize: expect.any(Number) })
    );
  });

  it('sorts by Ended with empty values last, so running executions stay out of the way', async () => {
    render(<ExecutionList />);
    // `end_time` was in the API's allowlist all along but unreachable from the UI:
    // sortability lived in a lookup map that had drifted from the columns' own
    // `enableSorting`. It now comes off `meta.sortField`, so the two cannot disagree.
    // Ended is hidden by default (Started plus Duration imply it), so show it first.
    await userEvent.click(screen.getByRole('button', { name: /columns/i }));
    await userEvent.click(await screen.findByRole('checkbox', { name: /ended/i }));
    await userEvent.keyboard('{Escape}');
    await userEvent.click(screen.getByRole('columnheader', { name: /ended/i }));
    expect(mockHook).toHaveBeenLastCalledWith(
      {
        sort_by: 'end_time',
        sort_order: 'asc',
        sort_nulls: 'last',
        secondary_sort_by: 'start_time',
        secondary_sort_order: 'desc',
      },
      expect.objectContaining({ pageSize: expect.any(Number) })
    );
  });

  it('offers no sort affordance on columns the backend cannot sort', () => {
    render(<ExecutionList />);
    // No `meta.sortField` -> not sortable, without a second `enableSorting` flag
    // to keep in sync. Pipeline is NOT in this list any more: it sorts on
    // `pipeline_name`, which is the companion to filtering by pipeline.
    for (const name of [/^file$/i, /trigger/i, /^error$/i]) {
      expect(screen.getByRole('columnheader', { name })).not.toHaveAttribute('aria-sort');
    }
  });

  it('sorts by pipeline name, so a multi-pipeline list can be read in blocks', async () => {
    render(<ExecutionList />);
    // The filter narrows to a handful of pipelines; this is how you then read them one
    // group at a time instead of interleaved by time. Low-cardinality, so the grid
    // attaches the declared secondary sort (Started, newest-first) — without it, runs
    // of the same pipeline would sit in no defined order.
    await userEvent.click(screen.getByRole('columnheader', { name: /^pipeline$/i }));
    expect(mockHook).toHaveBeenLastCalledWith(
      {
        sort_by: 'pipeline_name',
        sort_order: 'asc',
        // The projection treats `pipeline_name` as optional, so a nameless run must not
        // lead an A–Z sort.
        sort_nulls: 'last',
        secondary_sort_by: 'start_time',
        secondary_sort_order: 'desc',
      },
      expect.objectContaining({ pageSize: expect.any(Number) })
    );
  });

  it('pushes the debounced search box value into the query as `q`', async () => {
    render(<ExecutionList />);
    await userEvent.type(screen.getByRole('textbox'), 'foo');
    // Debounced (300ms): the value lands on the query key after the delay, not per keystroke.
    await waitFor(() =>
      expect(mockHook).toHaveBeenLastCalledWith(
        expect.objectContaining({ q: 'foo' }),
        expect.objectContaining({ pageSize: expect.any(Number) })
      )
    );
  });

  it('opens the execution detail drawer when a row is clicked', async () => {
    render(<ExecutionList />);
    // The detail drawer is closed initially.
    expect(screen.queryByTestId('execution-detail')).not.toBeInTheDocument();
    // Click the row (the pipeline-name cell is a stable, visible hit target).
    await userEvent.click(screen.getByText('Ingest Pipeline'));
    await waitFor(() => expect(screen.getByTestId('execution-detail')).toBeInTheDocument());
    expect(mockUseExecution).toHaveBeenCalledWith('exec-1234567890ab');
  });

  it('renders single rows with no disclosure arrow', () => {
    // The expanded body showed the involved assets, but its input asset was an
    // opaque UID rather than the object name and its "registered in catalog"
    // line was never populated — a disclosure control on every row that opened
    // a panel the user could not act on. The same assets live in the detail
    // drawer a row click opens.
    render(<ExecutionList />);
    expect(screen.queryByRole('button', { name: /expand row/i })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /collapse row/i })).not.toBeInTheDocument();
  });

  it('virtualizes from the very first row, not after a threshold', async () => {
    render(<ExecutionList />); // beforeEach sets a single execution
    // Executions are unbounded, so a threshold would always be crossed eventually and
    // the list would swap page scrolling for an inner scroller mid-session, moving the
    // rows under the reader. Windowing from row one keeps one scroll context.
    expect(await screen.findByRole('grid')).toHaveClass('dg-virtual-scroll');
  });

  it('stays virtualized for a large loaded list', async () => {
    const many = Array.from({ length: 60 }, (_, i) =>
      makeExecution({ executionId: `exec-${i}`, pipelineName: `P${i}` })
    );
    mockHook.mockReturnValue(makeQuery(many));
    render(<ExecutionList />);
    const gridEl = await screen.findByRole('grid');
    expect(gridEl).toHaveClass('dg-virtual-scroll');
  });
});

// Filter bar

describe('ExecutionList — filter bar', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockHook.mockReturnValue(
      makeQuery([
        makeExecution({ executionId: 'e-1', triggerSource: 's3', environmentSlug: 'prod' }),
        makeExecution({ executionId: 'e-2', triggerSource: 'schedule', environmentSlug: 'dev' }),
      ])
    );
    mockUseExecution.mockReturnValue({ data: makeExecution(), isLoading: false });
    mockUseExecutionTimeline.mockReturnValue({ data: [], isLoading: false });
    mockUseExecutionFacets.mockReturnValue(makeFacets());
    liveState.isConnected = false;
    liveState.showPausedIndicator = false;
    routerSearch.current = {};
    mockNavigate.mockClear();
  });

  /** Latest filters object handed to the query hook. */
  const lastFilters = () => {
    const { calls } = mockHook.mock;
    return calls[calls.length - 1]?.[0] as Record<string, unknown>;
  };

  /** The search params the list last asked the router for, given the current ones. */
  const lastUrl = () => {
    const { calls } = mockNavigate.mock;
    const call = calls[calls.length - 1]?.[0] as {
      replace: boolean;
      search: (prev: Record<string, unknown>) => Record<string, unknown>;
    };
    expect(call.replace).toBe(true);
    return call.search(routerSearch.current);
  };

  it('starts filtered to the pipelines named by ?pipelines= (canvas Runs dock link)', () => {
    routerSearch.current = { pipelines: 'template:default-video', executionId: 'e-1' };
    render(<ExecutionList />);
    // The values are pipeline LINEAGE ids, sent as the `pipeline` axis.
    expect(lastFilters()).toMatchObject({ pipeline: 'template:default-video' });
    const next = lastUrl();
    expect(next.pipelines).toBe('template:default-video');
    expect(next.executionId).toBe('e-1');
  });

  it('filters to one fan-out group from ?fanOutGroupId= and keeps it in the URL', () => {
    routerSearch.current = { fanOutGroupId: 'fo_abc' };
    render(<ExecutionList />);
    expect(lastFilters()).toMatchObject({ fanOutGroupId: 'fo_abc' });
    // It is what a shared link shows.
    expect(lastUrl().fanOutGroupId).toBe('fo_abc');
    expect(screen.getByText(/fan-out group: fo_abc/i)).toBeInTheDocument();
  });

  it('starts unfiltered without a deep link, and writes no filter into the URL', () => {
    render(<ExecutionList />);
    expect(lastFilters()).not.toHaveProperty('pipeline');
    const next = lastUrl();
    for (const key of ['q', 'status', 'pipelines', 'trigger', 'environment', 'range', 'test']) {
      expect(next[key]).toBeUndefined();
    }
    expect(next.executionId).toBeUndefined();
  });

  it('opens filtered by what the URL names, so a filtered view can be shared', () => {
    // `?status=FAILED` used to be ignored: the filters lived only in component state,
    // so a reload or a pasted link always showed the unfiltered list.
    routerSearch.current = { status: 'FAILED,timed_out,bogus', q: 'hap.mov', test: true };
    render(<ExecutionList />);
    expect(lastFilters()).toMatchObject({
      status: 'failed,timed_out',
      q: 'hap.mov',
      include_test: true,
    });
  });

  it('writes the open run and the chosen filters into the URL', async () => {
    render(<ExecutionList />);
    // The pipeline name appears in the filter's option list as well as the row.
    await userEvent.click(screen.getAllByRole('gridcell', { name: 'Ingest Pipeline' })[0]);
    await waitFor(() => expect(lastUrl().executionId).toBe('e-1'));
  });

  it('says nothing matches, not that nothing has run, when filters hide every run', () => {
    routerSearch.current = { status: 'failed' };
    mockHook.mockReturnValue(makeQuery([]));
    render(<ExecutionList />);
    expect(screen.getByTestId('executions-no-match')).toBeInTheDocument();
    expect(screen.queryByText(/no executions yet/i)).not.toBeInTheDocument();
  });

  it('keeps the whole filter bar on one row', () => {
    render(<ExecutionList />);
    // Triage reaches for status and time, so those stay on the row; the low-traffic
    // axes and the test-run scope sit behind one grouped trigger, which is what stops
    // the row wrapping onto a second line.
    expect(screen.getByRole('button', { name: /status/i })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /started/i })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /^more/i })).toBeInTheDocument();
    // Grouped, not hidden behind the old inline disclosure panel.
    expect(screen.queryByRole('button', { name: /more filters/i })).not.toBeInTheDocument();
    // The scope switch is no longer parked in the chips row on its own line.
    expect(screen.queryByRole('switch', { name: /test runs/i })).not.toBeInTheDocument();
  });

  it('badges the grouped trigger so a filter set inside it is never silent', async () => {
    render(<ExecutionList />);
    await userEvent.click(screen.getByRole('button', { name: /^more/i }));
    await userEvent.click(await screen.findByRole('checkbox', { name: /^s3\b/i }));

    // Close first: RAC marks the rest of the page aria-hidden while a popover is
    // open, so neither the trigger nor the chips are queryable until it dismisses.
    await userEvent.keyboard('{Escape}');

    // The count is in the accessible name, not only the visual badge: a grouped
    // filter with an unbadged trigger is the invisible-filter defect this replaced.
    await waitFor(() =>
      expect(screen.getByRole('button', { name: /more, 1 selected/i })).toBeInTheDocument()
    );
    // And it is stated outside the closed control too, as a chip.
    expect(screen.getByText(/trigger: s3/i)).toBeInTheDocument();
  });

  it('sends multiple statuses comma-joined, which the single-select could not', async () => {
    render(<ExecutionList />);
    await userEvent.click(screen.getByRole('button', { name: /status/i }));
    await userEvent.click(screen.getByRole('checkbox', { name: /^failed\b/i }));
    await userEvent.click(screen.getByRole('checkbox', { name: /^timed out\b/i }));

    await waitFor(() => expect(lastFilters().status).toBe('failed,timed_out'));
  });

  it('offers trigger values from the server facet, not a free-text box', async () => {
    render(<ExecutionList />);
    await userEvent.click(screen.getByRole('button', { name: /^more/i }));
    // Both values come from the facet aggregation over ALL runs, with counts.
    // Previously these were derived from whichever rows had loaded — so a value that
    // had not scrolled past was undiscoverable — and before that, free-text boxes that
    // required knowing the exact backend token.
    expect(await screen.findByRole('checkbox', { name: 's3, 4' })).toBeInTheDocument();
    expect(screen.getByRole('checkbox', { name: 'schedule, 1' })).toBeInTheDocument();
  });

  it('turns a relative range preset into a startTimeAfter bound', async () => {
    render(<ExecutionList />);
    expect(lastFilters().startTimeAfter).toBeUndefined(); // "Any time" by default

    await userEvent.click(screen.getByRole('button', { name: /started/i }));
    // A radio list in a popover now, not a Select: the same control also holds the
    // custom range, which a Select could not.
    await userEvent.click(await screen.findByRole('radio', { name: /last 24 hours/i }));

    await waitFor(() => expect(typeof lastFilters().startTimeAfter).toBe('string'));
    // Relative, so no `startTimeBefore` and no UTC-day-boundary rounding: the two
    // date inputs this replaced shifted a user in UTC-5 by five hours.
    expect(lastFilters().startTimeBefore).toBeUndefined();
  });

  it('offers a custom range on a themed calendar, and sends the bounds as UTC', async () => {
    render(<ExecutionList />);
    await userEvent.click(screen.getByRole('button', { name: /started/i }));
    await userEvent.click(await screen.findByRole('radio', { name: /custom/i }));

    // Two stacked pickers, one per bound. The inline RAC range picker was about twice
    // the width of a normal field and gave no way to attach a time to a specific end.
    const calendarTriggers = () =>
      screen.getAllByRole('button').filter((b) => b.className.includes('ml-auto'));
    expect(calendarTriggers()).toHaveLength(2);

    // Day cells are labelled buttons, i.e. real DOM. The native control this replaced
    // drew its calendar as browser chrome, so there was nothing here to click at all.
    const dayCells = () =>
      screen
        .getAllByRole('button')
        .filter((b) => /^\w+day, \w+ \d+, \d{4}$/.test(b.getAttribute('aria-label') ?? ''));

    // `from` — while the popover is open RAC marks the rest of the page aria-hidden,
    // so the only grid reachable here is the calendar's.
    await userEvent.click(calendarTriggers()[0]);
    expect(await screen.findByRole('grid')).toBeInTheDocument();
    let days = dayCells();
    expect(days.length).toBeGreaterThan(10);
    await userEvent.click(days[8]);

    // `to` — its own calendar, which is what lets each end carry its own time.
    await userEvent.click(calendarTriggers()[1]);
    days = dayCells();
    await userEvent.click(days[12]);

    await waitFor(() => expect(lastFilters().startTimeAfter).toBeDefined());
    // Local time in, UTC on the wire — the bare `date` inputs this replaced assumed
    // midnight UTC and shifted a reader in UTC-5 by five hours.
    expect(String(lastFilters().startTimeAfter)).toMatch(/Z$/);
    expect(String(lastFilters().startTimeBefore)).toMatch(/Z$/);
  });

  it('does not claim a narrowing for Custom until a bound is entered', async () => {
    render(<ExecutionList />);
    await userEvent.click(screen.getByRole('button', { name: /started/i }));
    await userEvent.click(await screen.findByRole('radio', { name: /custom/i }));
    await userEvent.keyboard('{Escape}');

    // Selecting Custom and typing nothing filters nothing, so there is no chip and no
    // badge to imply otherwise. The TRIGGER does now read "Custom range…" — that is
    // its value, not a claim about narrowing — so this asserts the chip, not the text.
    expect(lastFilters().startTimeAfter).toBeUndefined();
    expect(screen.queryByRole('button', { name: /remove filter/i })).not.toBeInTheDocument();
    expect(screen.queryByText(/^filtered by$/i)).not.toBeInTheDocument();
  });

  it('puts the filters and the column manager on one header row', () => {
    render(<ExecutionList />);
    // This grid has `reordering` but no grid-owned `globalFilter`, so before the
    // header took a consumer slot it rendered a row whose only content was the
    // right-aligned Columns button, directly above the column headers.
    const start = document.querySelector('.dg-toolbar-start');
    const end = document.querySelector('.dg-toolbar-end');
    expect(start).toContainElement(screen.getByRole('button', { name: /started/i }));
    expect(start).toContainElement(screen.getByRole('textbox'));
    expect(end).toContainElement(screen.getByRole('button', { name: /column/i }));
    expect(document.querySelectorAll('.dg-toolbar')).toHaveLength(1);
  });

  it('shows a chip per active filter and removes just that one', async () => {
    render(<ExecutionList />);
    await userEvent.click(screen.getByRole('button', { name: /status/i }));
    await userEvent.click(screen.getByRole('checkbox', { name: /^failed\b/i }));
    await userEvent.keyboard('{Escape}');

    const chipRemove = await screen.findByRole('button', { name: /remove filter status: failed/i });
    await userEvent.click(chipRemove);
    await waitFor(() => expect(lastFilters().status).toBeUndefined());
  });

  it('clear all resets every filter including the search box', async () => {
    render(<ExecutionList />);
    await userEvent.type(screen.getByRole('textbox'), 'boom');
    await userEvent.click(screen.getByRole('button', { name: /status/i }));
    await userEvent.click(screen.getByRole('checkbox', { name: /^failed\b/i }));
    await userEvent.keyboard('{Escape}');

    await waitFor(() => expect(lastFilters().status).toBe('failed'));

    await userEvent.click(await screen.findByRole('button', { name: /clear all/i }));

    // The control this replaces cleared 5 of 7 filters and skipped search + status.
    await waitFor(() => {
      const f = lastFilters();
      expect(f.status).toBeUndefined();
      expect(f.q).toBeUndefined();
    });
    expect(screen.getByRole('textbox')).toHaveValue('');
  });

  it('announces the test-run scope with a chip, since it sits behind a closed control', async () => {
    render(<ExecutionList />);
    await userEvent.click(screen.getByRole('button', { name: /^more/i }));
    await userEvent.click(await screen.findByRole('switch', { name: /test runs/i }));

    await waitFor(() => expect(lastFilters().include_test).toBe(true));
    // Scope rather than a filter, but it still changes which runs exist for the view,
    // and it is now behind a grouped popover — so it has to announce itself out here.
    expect(await screen.findByText(/including test runs/i)).toBeInTheDocument();
  });

  it('drops the selection when a filter changes', async () => {
    render(<ExecutionList />);
    // Positional, following DataGrid's own Selection test: RAC renders the row
    // checkbox as a label-wrapped input whose aria-label is not what
    // dom-accessibility-api computes as the accessible name.
    const [, firstRow] = screen.getAllByRole('checkbox');
    await userEvent.click(firstRow);
    // The bulk bar is the user-visible consequence of holding a selection.
    expect(await screen.findByRole('region', { name: /selected/i })).toBeInTheDocument();

    // Consumer-owned filters bypass the grid's own ephemeral-selection invariant, so
    // without an explicit clear a bulk re-drive could act on rows no longer loaded —
    // and the handler would report them as "not terminal", the wrong explanation.
    await userEvent.click(screen.getByRole('button', { name: /status/i }));
    await userEvent.click(screen.getByRole('checkbox', { name: /^failed\b/i }));

    await waitFor(() =>
      expect(screen.queryByRole('region', { name: /selected/i })).not.toBeInTheDocument()
    );
  });
});

// Pipeline filter

describe('ExecutionList — pipeline filter', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockHook.mockReturnValue(makeQuery([makeExecution()]));
    mockUseExecution.mockReturnValue({ data: makeExecution(), isLoading: false });
    mockUseExecutionTimeline.mockReturnValue({ data: [], isLoading: false });
    mockUseExecutionFacets.mockReturnValue(makeFacets());
    liveState.isConnected = false;
    liveState.showPausedIndicator = false;
  });

  const lastFilters = () => {
    const { calls } = mockHook.mock;
    return calls[calls.length - 1]?.[0] as Record<string, unknown>;
  };

  const openPipelines = async () => {
    await userEvent.click(screen.getByRole('button', { name: /^pipeline/i }));
  };

  it('sits on the main filter row, not behind the grouped More trigger', () => {
    render(<ExecutionList />);
    // "Which pipeline" is a first-order triage question, so it belongs beside status
    // and time rather than in the drawer of low-traffic axes.
    const start = document.querySelector('.dg-toolbar-start');
    expect(start).toContainElement(screen.getByRole('button', { name: /^pipeline/i }));
  });

  it('loads its options on page visit, not on the first popover open', () => {
    render(<ExecutionList />);

    // Requested during the initial render, with no interaction and no `enabled` gate.
    // Deferring until a popover opens would save a request and spend the saving at the
    // worst moment: the first open would show an empty panel, which a user cannot
    // distinguish from an axis that genuinely has no values. `useExecutionFacets`
    // defaults to enabled, so passing anything falsy as the second argument is what a
    // regression would look like.
    expect(mockUseExecutionFacets).toHaveBeenCalled();
    expect(mockUseExecutionFacets.mock.calls[0][1]).not.toBe(false);
  });

  it('lists pipelines by NAME while filtering by id', async () => {
    render(<ExecutionList />);
    await openPipelines();

    // The option a user reads is the pipeline's name...
    await userEvent.click(await screen.findByRole('checkbox', { name: 'Ingest Pipeline, 5' }));

    // ...but the id is what goes on the wire. A name is neither stable across a rename
    // nor unique between pipelines, so filtering by it would be wrong twice over.
    await waitFor(() => expect(lastFilters().pipeline).toBe('p1'));
  });

  it('filters a re-installed pipeline by its lineage, as one option', async () => {
    // A default pipeline that is installed again gets a new pipeline id and keeps its
    // lineage. The server groups by lineage, so there is one option, and its one
    // value is what goes on the wire: no ids are merged in the browser.
    mockUseExecutionFacets.mockReturnValue(
      makeFacets({
        pipeline: {
          axis: 'pipeline',
          values: [
            { value: 'template:default-video', count: 189, label: 'Default-Video-Pipeline' },
            { value: 'p2', count: 60, label: 'Transcode Pipeline' },
          ],
          truncated: false,
        },
      })
    );
    render(<ExecutionList />);
    await openPipelines();

    await userEvent.click(
      await screen.findByRole('checkbox', { name: 'Default-Video-Pipeline, 189' })
    );
    await waitFor(() => expect(lastFilters().pipeline).toBe('template:default-video'));
    expect(lastFilters()).not.toHaveProperty('pipeline_id');
  });

  it('sends several pipelines comma-joined for the API to OR', async () => {
    render(<ExecutionList />);
    await openPipelines();
    await userEvent.click(await screen.findByRole('checkbox', { name: 'Ingest Pipeline, 5' }));
    await userEvent.click(screen.getByRole('checkbox', { name: 'Transcode Pipeline, 3' }));

    // This is the whole point of the multi-select: comparing two pipelines' runs. The
    // endpoint rejected two ids with a 422 before it was widened.
    await waitFor(() => expect(lastFilters().pipeline).toBe('p1,p2'));
  });

  it('sends no pipeline filter while nothing is picked', () => {
    render(<ExecutionList />);
    // An empty selection must widen to "all", never to a filter matching nothing.
    expect(lastFilters().pipeline).toBeUndefined();
  });

  it('names its chip with the pipeline, not the id a reader cannot place', async () => {
    render(<ExecutionList />);
    await openPipelines();
    await userEvent.click(await screen.findByRole('checkbox', { name: 'Ingest Pipeline, 5' }));
    await userEvent.keyboard('{Escape}');

    expect(await screen.findByText(/pipeline: ingest pipeline/i)).toBeInTheDocument();
  });

  it('removes just that pipeline from its chip', async () => {
    render(<ExecutionList />);
    await openPipelines();
    await userEvent.click(await screen.findByRole('checkbox', { name: 'Ingest Pipeline, 5' }));
    await userEvent.click(screen.getByRole('checkbox', { name: 'Transcode Pipeline, 3' }));
    await userEvent.keyboard('{Escape}');

    await waitFor(() => expect(lastFilters().pipeline).toBe('p1,p2'));
    await userEvent.click(
      await screen.findByRole('button', { name: /remove filter pipeline: ingest pipeline/i })
    );

    await waitFor(() => expect(lastFilters().pipeline).toBe('p2'));
  });

  it('is reset by clear all', async () => {
    render(<ExecutionList />);
    await openPipelines();
    await userEvent.click(await screen.findByRole('checkbox', { name: 'Ingest Pipeline, 5' }));
    await userEvent.keyboard('{Escape}');
    await waitFor(() => expect(lastFilters().pipeline).toBe('p1'));

    await userEvent.click(await screen.findByRole('button', { name: /clear all/i }));
    await waitFor(() => expect(lastFilters().pipeline).toBeUndefined());
  });

  it('asks for facets with the same narrowing filters as the rows', async () => {
    render(<ExecutionList />);
    await userEvent.click(screen.getByRole('button', { name: /status/i }));
    await userEvent.click(screen.getByRole('checkbox', { name: /^failed\b/i }));

    // Options that were counted under different predicates than the rows would offer a
    // pipeline and then show an empty page.
    await waitFor(() =>
      expect(mockUseExecutionFacets).toHaveBeenLastCalledWith(
        expect.objectContaining({ status: 'failed' })
      )
    );
  });

  it('does not refetch the options when only the sort changes', async () => {
    render(<ExecutionList />);

    await userEvent.click(screen.getByRole('columnheader', { name: /^pipeline$/i }));

    // Sorting reorders the same result set, so every count is unchanged. The facets query
    // takes `narrowingFilters`, which deliberately excludes the sort params, so the
    // argument must be unchanged across the sort — re-rendering may call the hook again,
    // but with the same filters the cache answers it instead of the server.
    const calls = mockUseExecutionFacets.mock.calls;
    expect(calls.length).toBeGreaterThan(1);
    expect(calls[calls.length - 1][0]).toEqual(calls[0][0]);
  });

  it('keeps a selected pipeline listed even when the facet stops reporting it', async () => {
    // Reachable: the server counts each axis without its own selection, but a pipeline
    // with no runs under the OTHER filters has no bucket at all. Without the union it
    // would vanish from its own list while still filtering the table — applied, visible
    // as a chip, and impossible to untick from the control that set it.
    mockUseExecutionFacets.mockReturnValue(
      makeFacets({
        pipeline: {
          axis: 'pipeline',
          values: [{ value: 'p2', count: 3, label: 'Transcode Pipeline' }],
          truncated: false,
        },
      })
    );
    render(<ExecutionList />);
    await openPipelines();
    await userEvent.click(await screen.findByRole('checkbox', { name: 'Transcode Pipeline, 3' }));
    await userEvent.keyboard('{Escape}');
    await waitFor(() => expect(lastFilters().pipeline).toBe('p2'));

    // Now the facet drops it entirely.
    mockUseExecutionFacets.mockReturnValue(
      makeFacets({
        pipeline: { axis: 'pipeline', values: [], truncated: false },
      })
    );
    await userEvent.click(screen.getByRole('button', { name: /remove filter/i }));

    // It was still tickable — the chip removal proves the selection stayed reachable.
    await waitFor(() => expect(lastFilters().pipeline).toBeUndefined());
  });

  it('admits when the server capped the option list', async () => {
    mockUseExecutionFacets.mockReturnValue(
      makeFacets({
        pipeline: {
          axis: 'pipeline',
          values: [{ value: 'p1', count: 5, label: 'Ingest Pipeline' }],
          truncated: true,
        },
      })
    );
    render(<ExecutionList />);
    await openPipelines();

    // Search only filters what came back, so on a truncated axis a pipeline can be
    // missing AND unfindable. Silence there would read as "it has never run".
    const hint = await screen.findByText(/some are not listed/i);
    expect(hint).toBeInTheDocument();

    // And it reaches assistive tech as the group's description, not just as text
    // sitting nearby that a screen-reader user may never navigate to.
    expect(screen.getByRole('group', { name: /^pipeline$/i })).toHaveAttribute(
      'aria-describedby',
      hint.id
    );
  });

  it('says the axis has no values rather than rendering an empty panel', async () => {
    // What a 503 from the search service looks like here: no options. The list has its
    // own degraded banner; the filter just has nothing to offer.
    mockUseExecutionFacets.mockReturnValue({
      data: undefined,
      isLoading: false,
      isError: true,
      isStale: false,
      refetch: vi.fn(),
    });
    render(<ExecutionList />);
    await openPipelines();

    expect(await screen.findByText(/no values yet/i)).toBeInTheDocument();
  });

  it('counts statuses with no runs as zero, not as unknown', async () => {
    render(<ExecutionList />);
    await userEvent.click(screen.getByRole('button', { name: /status/i }));

    // The status set is closed at five values and cannot hit the server's bucket cap,
    // so the aggregation is complete: a missing bucket means none, and reporting
    // nothing there would read as "not measured".
    expect(await screen.findByRole('checkbox', { name: 'Aborted, 0' })).toBeInTheDocument();
    expect(screen.getByRole('checkbox', { name: 'Failed, 2' })).toBeInTheDocument();
  });

  it('refreshes stale options when the panel is opened', async () => {
    // The only non-disruptive refresh point. refetchOnWindowFocus is off globally and
    // this query is not polled, so without it a pipeline whose first run started after
    // page load would be missing from the list with no way to make it appear.
    const refetch = vi.fn();
    mockUseExecutionFacets.mockReturnValue({ ...makeFacets(), isStale: true, refetch });
    render(<ExecutionList />);

    expect(refetch).not.toHaveBeenCalled();
    await openPipelines();
    expect(refetch).toHaveBeenCalledTimes(1);
  });

  it('does not refetch on open while the options are still fresh', async () => {
    // Otherwise every popover open costs an aggregation, which is the cost the 60s
    // staleTime exists to avoid.
    const refetch = vi.fn();
    mockUseExecutionFacets.mockReturnValue({ ...makeFacets(), isStale: false, refetch });
    render(<ExecutionList />);

    await openPipelines();
    expect(refetch).not.toHaveBeenCalled();
  });
});

// Live / staleness indicator

describe('ExecutionList — staleness indicator', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockHook.mockReturnValue(makeQuery([makeExecution()]));
    mockUseExecution.mockReturnValue({ data: makeExecution(), isLoading: false });
    mockUseExecutionTimeline.mockReturnValue({ data: [], isLoading: false });
    mockUseExecutionFacets.mockReturnValue(makeFacets());
    liveState.isConnected = false;
    liveState.showPausedIndicator = false;
  });

  it('shows nothing while the socket is healthy', () => {
    liveState.isConnected = true;
    render(<ExecutionList />);
    // The steady-state green "Live" pill is gone: a permanently-green badge reports
    // that nothing is wrong, which is already the default assumption.
    expect(screen.queryByText(/^live$/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/paused/i)).not.toBeInTheDocument();
  });

  it('surfaces the paused state, which does mean the list may be behind', () => {
    liveState.showPausedIndicator = true;
    render(<ExecutionList />);
    expect(screen.getByText(/paused/i)).toBeInTheDocument();
  });
});
