/**
 * PipelineRunsDock — canvas Runs dock.
 *
 * Verifies the dock: queries this pipeline's runs SERVER-SIDE (filters → list +
 * facets params), lays the list out under the toolbar, pages with "Load more",
 * highlights the run on the canvas, renders loading / error / empty states, filters
 * cold runs, opens a replay on select, and deep-links into the Executions page.
 */

import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { PipelineRunsDock } from '../PipelineRunsDock';
import type { Execution } from '../../types';

const {
  mockUseExecutionsInfinite,
  mockUseExecutionFacets,
  mockUseExecutionWebSocket,
  mockNavigate,
  mockSearch,
} = vi.hoisted(() => ({
  mockUseExecutionsInfinite: vi.fn(),
  mockUseExecutionFacets: vi.fn(),
  mockUseExecutionWebSocket: vi.fn(),
  mockNavigate: vi.fn(),
  mockSearch: { current: {} as Record<string, unknown> },
}));

vi.mock('../../api/executions', () => ({
  EXECUTIONS_STALE_TIME_MS: 15000,
  useExecutionsInfinite: (...args: unknown[]) => mockUseExecutionsInfinite(...args),
  useExecutionFacets: (...args: unknown[]) => mockUseExecutionFacets(...args),
}));
vi.mock('../../hooks/useExecutionWebSocket', () => ({
  useExecutionWebSocket: (...args: unknown[]) => mockUseExecutionWebSocket(...args),
}));
vi.mock('@tanstack/react-router', () => ({
  useNavigate: () => mockNavigate,
  useSearch: () => mockSearch.current,
}));

function run(overrides: Partial<Execution> = {}): Execution {
  return {
    id: overrides.executionId ?? 'e',
    executionId: 'exec-a',
    pipelineId: 'p1',
    pipelineName: 'Ingest',
    status: 'succeeded',
    startTime: '2026-07-01T10:00:00Z',
    durationSeconds: 65,
    createdAt: '2026-07-01T10:00:00Z',
    ...overrides,
  } as Execution;
}

function listResult(items: Execution[], overrides: Record<string, unknown> = {}) {
  return {
    data: { pages: [{ data: { items, pagination: { hasMore: false } } }] },
    isLoading: false,
    isError: false,
    hasNextPage: false,
    isFetchingNextPage: false,
    fetchNextPage: vi.fn(),
    refetch: vi.fn(),
    ...overrides,
  };
}

function facets(counts: Record<string, number>) {
  return {
    data: {
      status: {
        axis: 'status',
        truncated: false,
        values: Object.entries(counts).map(([value, count]) => ({ value, count })),
      },
    },
  };
}

describe('PipelineRunsDock', () => {
  beforeEach(() => {
    mockUseExecutionsInfinite.mockReset();
    mockUseExecutionFacets.mockReset();
    mockUseExecutionWebSocket.mockReset();
    mockNavigate.mockReset();
    mockSearch.current = {};
    mockUseExecutionFacets.mockReturnValue({ data: undefined });
    mockUseExecutionWebSocket.mockReturnValue({
      isConnected: true,
      status: 'connected',
      refetching: false,
      showPausedIndicator: false,
    });
  });

  it('queries this pipeline server-side, newest first, without test runs', () => {
    // Same default as the Executions page: the two used to open with opposite
    // defaults, so one pipeline showed a different run count in each.
    mockUseExecutionsInfinite.mockReturnValue(listResult([run()]));
    render(<PipelineRunsDock pipelineId="p1" isOpen onClose={vi.fn()} />);

    const [listFilters] = mockUseExecutionsInfinite.mock.lastCall!;
    expect(listFilters).toMatchObject({
      pipeline_id: 'p1',
      sort_by: 'start_time',
      sort_order: 'desc',
    });
    expect(listFilters).not.toHaveProperty('include_test');
    const [facetFilters] = mockUseExecutionFacets.mock.lastCall!;
    expect(facetFilters).toEqual({ pipeline_id: 'p1' });
    expect(mockUseExecutionWebSocket).toHaveBeenCalledWith('p1');
  });

  it('lists test runs from the start when the host asks for them', () => {
    // The editor (where tests are started) and a run view showing a test run.
    mockUseExecutionsInfinite.mockReturnValue(listResult([run()]));
    render(<PipelineRunsDock pipelineId="p1" isOpen onClose={vi.fn()} defaultIncludeTest />);

    expect(mockUseExecutionsInfinite.mock.lastCall![0]).toMatchObject({ include_test: true });
    // Opening that way is not a filter the reader set, so it carries no chip.
    expect(screen.queryByText(/including test runs/i)).not.toBeInTheDocument();
  });

  it('does not fetch or subscribe while closed', () => {
    render(<PipelineRunsDock pipelineId="p1" isOpen={false} onClose={vi.fn()} />);
    expect(mockUseExecutionsInfinite).not.toHaveBeenCalled();
    expect(mockUseExecutionWebSocket).not.toHaveBeenCalled();
  });

  it('places the list directly under the toolbar, not centred', () => {
    mockUseExecutionsInfinite.mockReturnValue(listResult([run()]));
    render(<PipelineRunsDock pipelineId="p1" isOpen onClose={vi.fn()} />);

    const toolbar = screen.getByTestId('runs-dock-toolbar');
    const list = screen.getByTestId('runs-dock-list');
    // The toolbar sizes to its content and the list takes the rest from the top.
    expect(toolbar.className).toContain('shrink-0');
    expect(list.className).toContain('flex-1');
    expect(toolbar.compareDocumentPosition(list) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it('a stat tile filters by its status on the server, and clicking again clears it', async () => {
    mockUseExecutionsInfinite.mockReturnValue(listResult([run()]));
    mockUseExecutionFacets.mockReturnValue(facets({ succeeded: 7, failed: 2 }));
    render(<PipelineRunsDock pipelineId="p1" isOpen onClose={vi.fn()} />);

    const stats = screen.getByRole('group', { name: /run counts/i });
    expect(within(stats).getByRole('button', { name: /total/i })).toHaveTextContent('9');
    const failed = within(stats).getByRole('button', { name: /failed/i });
    await userEvent.click(failed);
    expect(mockUseExecutionsInfinite.mock.lastCall![0]).toMatchObject({ status: 'failed' });
    await userEvent.click(failed);
    expect(mockUseExecutionsInfinite.mock.lastCall![0]).not.toHaveProperty('status');
  });

  it('the header count follows the status filter, while the Total tile keeps the total', async () => {
    mockUseExecutionsInfinite.mockReturnValue(listResult([run()]));
    // The facet ignores its own axis, so these counts stay put when a status is picked.
    mockUseExecutionFacets.mockReturnValue(facets({ succeeded: 7, failed: 2 }));
    render(<PipelineRunsDock pipelineId="p1" isOpen onClose={vi.fn()} />);

    expect(screen.getByText('9 runs')).toBeInTheDocument();
    const stats = screen.getByRole('group', { name: /run counts/i });
    await userEvent.click(within(stats).getByRole('button', { name: /failed/i }));
    expect(screen.getByText('2 runs')).toBeInTheDocument();
    expect(within(stats).getByRole('button', { name: /total/i })).toHaveTextContent('9');
  });

  it('excluding test runs is a server scope with a removable chip', async () => {
    mockUseExecutionsInfinite.mockReturnValue(listResult([run()]));
    render(<PipelineRunsDock pipelineId="p1" isOpen onClose={vi.fn()} defaultIncludeTest />);

    await userEvent.click(screen.getByRole('switch', { name: /include test runs/i }));
    expect(mockUseExecutionsInfinite.mock.lastCall![0]).not.toHaveProperty('include_test');
    expect(screen.getByText(/excluding test runs/i)).toBeInTheDocument();
  });

  it('including test runs is a server scope with a removable chip', async () => {
    mockUseExecutionsInfinite.mockReturnValue(listResult([run()]));
    render(<PipelineRunsDock pipelineId="p1" isOpen onClose={vi.fn()} />);

    await userEvent.click(screen.getByRole('switch', { name: /include test runs/i }));
    expect(mockUseExecutionsInfinite.mock.lastCall![0]).toMatchObject({ include_test: true });
    expect(screen.getByText(/including test runs/i)).toBeInTheDocument();
  });

  it('opens a replay on select', async () => {
    mockUseExecutionsInfinite.mockReturnValue(listResult([run({ executionId: 'newer' })]));
    const onClose = vi.fn();
    render(<PipelineRunsDock pipelineId="p1" isOpen onClose={onClose} />);

    await userEvent.click(screen.getByRole('button', { name: /open run from .* on canvas/i }));
    expect(onClose).toHaveBeenCalled();
    expect(mockNavigate).toHaveBeenCalledWith({
      to: '/workflows/canvas/$pipelineId',
      params: { pipelineId: 'p1' },
      search: { executionId: 'newer' },
    });
  });

  it('highlights the run currently replayed on the canvas', () => {
    mockSearch.current = { executionId: 'b' };
    mockUseExecutionsInfinite.mockReturnValue(
      listResult([run({ executionId: 'a' }), run({ executionId: 'b' })])
    );
    render(<PipelineRunsDock pipelineId="p1" isOpen onClose={vi.fn()} />);

    const rows = screen.getAllByRole('button', { name: /open run from .* on canvas/i });
    expect(rows[0]).not.toHaveAttribute('aria-current');
    expect(rows[1]).toHaveAttribute('aria-current', 'true');
  });

  it('shows duration and version on each row', () => {
    mockUseExecutionsInfinite.mockReturnValue(listResult([run({ pipelineVersion: 4 })]));
    render(<PipelineRunsDock pipelineId="p1" isOpen onClose={vi.fn()} />);
    expect(screen.getByText('v4')).toBeInTheDocument();
    expect(screen.getByText(/1\s*m/i)).toBeInTheDocument();
  });

  it('pages with Load more', async () => {
    const fetchNextPage = vi.fn();
    mockUseExecutionsInfinite.mockReturnValue(
      listResult([run()], { hasNextPage: true, fetchNextPage })
    );
    render(<PipelineRunsDock pipelineId="p1" isOpen onClose={vi.fn()} />);
    await userEvent.click(screen.getByRole('button', { name: /load more/i }));
    expect(fetchNextPage).toHaveBeenCalled();
  });

  it('excludes cold (archived) runs from the dock', () => {
    mockUseExecutionsInfinite.mockReturnValue(
      listResult([
        run({ executionId: 'hot' }),
        { ...run({ executionId: 'cold' }), cold: true } as Execution,
      ])
    );
    render(<PipelineRunsDock pipelineId="p1" isOpen onClose={vi.fn()} />);
    expect(screen.getAllByRole('button', { name: /open run from .* on canvas/i })).toHaveLength(1);
  });

  it('shows the empty state when the pipeline has no runs', () => {
    mockUseExecutionsInfinite.mockReturnValue(listResult([]));
    render(<PipelineRunsDock pipelineId="p1" isOpen onClose={vi.fn()} />);
    expect(screen.getByText(/no runs for this pipeline/i)).toBeInTheDocument();
  });

  it('says when filters are hiding runs, and offers to clear them', async () => {
    mockUseExecutionsInfinite.mockReturnValue(listResult([]));
    mockUseExecutionFacets.mockReturnValue(facets({ succeeded: 3 }));
    render(<PipelineRunsDock pipelineId="p1" isOpen onClose={vi.fn()} />);

    await userEvent.click(
      within(screen.getByRole('group', { name: /run counts/i })).getByRole('button', {
        name: /failed/i,
      })
    );
    expect(screen.getByText(/no runs match these filters/i)).toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: /^clear filters$/i }));
    expect(mockUseExecutionsInfinite.mock.lastCall![0]).not.toHaveProperty('status');
  });

  it('shows an error with a retry', async () => {
    const refetch = vi.fn();
    mockUseExecutionsInfinite.mockReturnValue(
      listResult([], { data: undefined, isError: true, refetch })
    );
    render(<PipelineRunsDock pipelineId="p1" isOpen onClose={vi.fn()} />);
    expect(screen.getByRole('alert')).toHaveTextContent(/couldn't load runs/i);
    await userEvent.click(screen.getByRole('button', { name: /retry/i }));
    expect(refetch).toHaveBeenCalled();
  });

  it('shows skeleton rows while loading', () => {
    mockUseExecutionsInfinite.mockReturnValue(listResult([], { data: undefined, isLoading: true }));
    render(<PipelineRunsDock pipelineId="p1" isOpen onClose={vi.fn()} />);
    expect(screen.getByRole('list', { name: /loading runs/i })).toHaveAttribute(
      'aria-busy',
      'true'
    );
  });

  it('opens the Executions page filtered to this pipeline, by its lineage', async () => {
    mockUseExecutionsInfinite.mockReturnValue(
      listResult([run({ pipelineLineageId: 'template:default-video' })])
    );
    render(<PipelineRunsDock pipelineId="p1" isOpen onClose={vi.fn()} />);
    await userEvent.click(screen.getByRole('button', { name: /open in executions/i }));
    expect(mockNavigate).toHaveBeenCalledWith({
      to: '/workflows/executions',
      search: { pipelines: 'template:default-video' },
    });
  });

  it('falls back to the pipeline id while no listed run names a lineage', async () => {
    mockUseExecutionsInfinite.mockReturnValue(listResult([run()]));
    render(<PipelineRunsDock pipelineId="p1" isOpen onClose={vi.fn()} />);
    await userEvent.click(screen.getByRole('button', { name: /open in executions/i }));
    expect(mockNavigate).toHaveBeenCalledWith({
      to: '/workflows/executions',
      search: { pipelines: 'p1' },
    });
  });
});
