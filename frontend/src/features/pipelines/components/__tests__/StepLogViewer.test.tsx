/**
 * StepLogViewer — Unit Tests.
 *
 * The point of these tests is that the viewer's four outcomes stay DISTINCT.
 * "expired", "silent", "no matches for your filter" and "you may not read logs"
 * all render as an absence of log lines, and collapsing any two of them sends an
 * operator down the wrong path — e.g. hunting a bug in a step that was never
 * actually silent, only aged out.
 *
 * They also pin the "push filtering to the server" rule: a filter or an order
 * change must produce a NEW request, never a client-side slice of the page
 * already on screen (which would desync the cursor from what is visible).
 */

import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, opts?: Record<string, unknown>) =>
      opts ? `${key}:${JSON.stringify(opts)}` : key,
  }),
}));

const { useStepLogsMock } = vi.hoisted(() => ({ useStepLogsMock: vi.fn() }));

vi.mock('../../api/executions', () => ({
  useStepLogs: useStepLogsMock,
}));

import { ApiError } from '@/shared/api';
import { StepLogViewer } from '../StepLogViewer';
import { formatLogTimestamp } from '../stepInspectorModel';

function makeApiError(status: number, code: string): ApiError {
  return new ApiError({
    status,
    error: { code, message: 'x' },
  } as unknown as ConstructorParameters<typeof ApiError>[0]);
}

function response(overrides: Record<string, unknown> = {}) {
  return {
    executionId: 'e1',
    stepId: 'StepA',
    attempt: 0,
    logLines: [{ timestamp: 0, message: 'hello', logStream: 's1' }],
    truncated: false,
    nextToken: null,
    order: 'asc',
    logGroup: '/aws/lambda/ex2-dev-pipe-abc-stepa',
    logStream: 's1',
    nodeRunId: 'nr_1',
    retentionDays: 30,
    logsExpired: false,
    windowStart: 0,
    windowEnd: 1,
    ...overrides,
  };
}

function state(overrides: Record<string, unknown> = {}) {
  return { data: response(), isLoading: false, isFetching: false, error: null, ...overrides };
}

function renderViewer(props: Record<string, unknown> = {}) {
  return render(<StepLogViewer pipelineId="p1" executionId="e1" stepName="StepA" {...props} />);
}

/** The options object of the most recent useStepLogs call. */
function lastOptions(): Record<string, unknown> {
  const calls = useStepLogsMock.mock.calls;
  return calls[calls.length - 1][3] as Record<string, unknown>;
}

describe('StepLogViewer', () => {
  beforeEach(() => {
    useStepLogsMock.mockReset();
    useStepLogsMock.mockReturnValue(state());
  });

  // The four outcomes

  it('renders each log line as a row in a list', () => {
    renderViewer();
    const list = screen.getByTestId('log-lines');
    expect(list.tagName).toBe('OL');
    expect(list).toHaveTextContent('hello');
    expect(screen.getAllByTestId('log-row')).toHaveLength(1);
  });

  it('shows a structured line as level + sentence and folds the run identity away', async () => {
    const line = JSON.stringify({
      level: 'ERROR',
      location: 'handler:12',
      message: 'proxy failed',
      timestamp: '2026-01-01T00:00:00.000+00:00',
      service: 'node',
      node_run_id: 'nr_1',
      bucket: 'b',
    });
    useStepLogsMock.mockReturnValue(
      state({ data: response({ logLines: [{ timestamp: 0, message: line, logStream: 's' }] }) })
    );
    renderViewer();

    expect(screen.getByTestId('log-row-message')).toHaveTextContent('proxy failed');
    expect(screen.getByTestId('log-row')).toHaveAttribute('data-level', 'error');
    // The raw JSON blob is not what the row shows.
    expect(screen.getByTestId('log-row-message')).not.toHaveTextContent('node_run_id');

    await userEvent.click(screen.getByTestId('log-row-toggle'));
    expect(screen.getByTestId('log-row-details')).toBeInTheDocument();
    // Identity sits behind its own disclosure.
    expect(screen.getByTestId('log-row-identity').tagName).toBe('DETAILS');
  });

  it('narrows the loaded lines by level and says it is not a search', async () => {
    const lines = [
      { timestamp: 0, message: JSON.stringify({ level: 'INFO', message: 'fine' }), logStream: 's' },
      { timestamp: 1, message: JSON.stringify({ level: 'ERROR', message: 'bad' }), logStream: 's' },
    ];
    useStepLogsMock.mockReturnValue(state({ data: response({ logLines: lines }) }));
    renderViewer();
    await userEvent.click(screen.getByTestId('log-level-error'));

    expect(screen.getAllByTestId('log-row')).toHaveLength(1);
    expect(screen.getByTestId('log-showing')).toBeInTheDocument();
    // A view filter narrows what is loaded; it never becomes a server search.
    expect(lastOptions().q).toBeUndefined();
  });

  it('reports expired retention instead of an empty result', () => {
    useStepLogsMock.mockReturnValue(
      state({ data: response({ logLines: [], logsExpired: true, retentionDays: 14 }) })
    );
    renderViewer();

    expect(screen.getByTestId('logs-expired')).toHaveTextContent('"days":14');
    // Critically NOT the "step was silent" state.
    expect(screen.queryByTestId('logs-empty')).not.toBeInTheDocument();
  });

  it('reports a silent step distinctly from an expired one', () => {
    useStepLogsMock.mockReturnValue(state({ data: response({ logLines: [] }) }));
    renderViewer();

    expect(screen.getByTestId('logs-empty')).toHaveTextContent(
      'PIPELINES.EXECUTIONS.DETAIL.NO_LOGS'
    );
    expect(screen.queryByTestId('logs-expired')).not.toBeInTheDocument();
  });

  it('reports "no matches" when a filter is active, not "no logs"', async () => {
    renderViewer();
    // Filter first, then the (mocked) result comes back empty.
    await userEvent.type(screen.getByRole('searchbox'), 'nope{Enter}');
    useStepLogsMock.mockReturnValue(state({ data: response({ logLines: [] }) }));
    await userEvent.click(screen.getByTestId('logs-order-toggle')); // force a re-render

    expect(screen.getByTestId('logs-no-matches')).toBeInTheDocument();
    expect(screen.queryByTestId('logs-empty')).not.toBeInTheDocument();
  });

  it('renders the DISTINCT permission-denied state on 403', () => {
    useStepLogsMock.mockReturnValue(
      state({ data: undefined, error: makeApiError(403, 'FORBIDDEN') })
    );
    renderViewer();

    expect(screen.getByTestId('logs-permission-denied')).toBeInTheDocument();
    expect(screen.queryByTestId('logs-empty')).not.toBeInTheDocument();
    expect(screen.queryByTestId('logs-error')).not.toBeInTheDocument();
  });

  it('renders a generic error state for other failures', () => {
    useStepLogsMock.mockReturnValue(
      state({ data: undefined, error: makeApiError(500, 'INTERNAL_ERROR') })
    );
    renderViewer();

    expect(screen.getByTestId('logs-error')).toBeInTheDocument();
    expect(screen.queryByTestId('logs-permission-denied')).not.toBeInTheDocument();
  });

  it('shows a loading state while fetching', () => {
    useStepLogsMock.mockReturnValue(state({ data: undefined, isLoading: true }));
    renderViewer();
    expect(screen.getByTestId('logs-loading')).toBeInTheDocument();
  });

  // Server-side filtering / ordering / paging

  it('does not send a request per keystroke — only on submit', async () => {
    renderViewer();
    const callsBefore = useStepLogsMock.mock.calls.length;

    await userEvent.type(screen.getByRole('searchbox'), 'boom');
    // Re-renders happen (controlled input), but `q` must still be unset.
    expect(lastOptions().q).toBeUndefined();

    await userEvent.keyboard('{Enter}');
    expect(lastOptions().q).toBe('boom');
    expect(useStepLogsMock.mock.calls.length).toBeGreaterThan(callsBefore);
  });

  it('pushes the order change to the server rather than reversing locally', async () => {
    renderViewer();
    expect(lastOptions().order).toBe('asc');

    await userEvent.click(screen.getByTestId('logs-order-toggle'));
    expect(lastOptions().order).toBe('desc');
  });

  it('resets the cursor when the filter changes, so pages cannot interleave', async () => {
    useStepLogsMock.mockReturnValue(state({ data: response({ nextToken: 'cursor-1' }) }));
    renderViewer();

    await userEvent.click(screen.getByTestId('logs-load-more'));
    expect(lastOptions().nextToken).toBe('cursor-1');

    await userEvent.type(screen.getByRole('searchbox'), 'boom{Enter}');
    expect(lastOptions().nextToken).toBeUndefined();
    expect(lastOptions().q).toBe('boom');
  });

  it('appends the next page instead of replacing what was already read', async () => {
    useStepLogsMock.mockReturnValue(
      state({
        data: response({
          logLines: [{ timestamp: 0, message: 'page one', logStream: 's1' }],
          nextToken: 'cursor-1',
        }),
      })
    );
    renderViewer();

    useStepLogsMock.mockReturnValue(
      state({
        data: response({
          logLines: [{ timestamp: 1, message: 'page two', logStream: 's1' }],
          nextToken: null,
        }),
      })
    );
    await userEvent.click(screen.getByTestId('logs-load-more'));

    const list = screen.getByTestId('log-lines');
    expect(list).toHaveTextContent('page one');
    expect(list).toHaveTextContent('page two');
  });

  it('offers no "load more" without a cursor', () => {
    renderViewer();
    expect(screen.queryByTestId('logs-load-more')).not.toBeInTheDocument();
  });

  it('still reports truncation when a cursor exists', () => {
    useStepLogsMock.mockReturnValue(state({ data: response({ truncated: true, nextToken: 'c' }) }));
    renderViewer();
    expect(screen.getByTestId('logs-truncated')).toBeInTheDocument();
    expect(screen.getByTestId('logs-load-more')).toBeInTheDocument();
  });

  // Ergonomics

  it('shows timestamps by default, in UTC on request, and can hide them', async () => {
    useStepLogsMock.mockReturnValue(
      state({ data: response({ logLines: [{ timestamp: 0, message: 'x', logStream: 's' }] }) })
    );
    renderViewer();

    // The test environment's zone is not UTC, so the default reading differs.
    expect(screen.getByTestId('log-lines')).not.toHaveTextContent('00:00:00.000');
    await userEvent.click(screen.getByTestId('log-zone-toggle'));
    expect(screen.getByTestId('log-lines')).toHaveTextContent('00:00:00.000');
    await userEvent.click(screen.getByTestId('log-timestamp-toggle'));
    expect(screen.getByTestId('log-lines')).not.toHaveTextContent('00:00:00.000');
  });

  it('names the log group so the query can be widened in the console', () => {
    renderViewer();
    expect(screen.getByTestId('logs-source')).toHaveTextContent('ex2-dev-pipe-abc-stepa');
  });

  it('lets the log group name be copied, since it is there to be taken elsewhere', async () => {
    // `setup()` is what installs a clipboard in this environment.
    const user = userEvent.setup();
    const writeText = vi.spyOn(navigator.clipboard, 'writeText').mockResolvedValue();
    renderViewer();
    await user.click(screen.getByTestId('logs-source-copy'));
    expect(writeText).toHaveBeenCalledWith('/aws/lambda/ex2-dev-pipe-abc-stepa');
  });

  it('tails a running step and marks it as following', () => {
    renderViewer({ live: true });
    expect(lastOptions().live).toBe(true);
    expect(screen.getByTestId('logs-live')).toBeInTheDocument();
  });

  it('does not claim to be following a finished step', () => {
    renderViewer();
    expect(screen.queryByTestId('logs-live')).not.toBeInTheDocument();
  });

  it('passes the enabled gate through so a closed tab fetches nothing', () => {
    renderViewer({ enabled: false });
    expect(lastOptions().enabled).toBe(false);
  });
});

describe('formatLogTimestamp', () => {
  it('renders an epoch-ms value as HH:MM:SS.mmm', () => {
    expect(formatLogTimestamp(0)).toBe('00:00:00.000');
  });

  it('does not invent a time for a missing timestamp', () => {
    expect(formatLogTimestamp(null).trim()).toBe('—');
  });
});
