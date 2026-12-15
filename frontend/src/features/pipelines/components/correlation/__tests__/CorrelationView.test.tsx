/**
 * CorrelationView — what the view says about the story, not how it draws it.
 *
 * The canvas is stubbed (xyflow needs a measured DOM); what is pinned here is the
 * honesty layer around it: completeness notices, the final / in-progress verdict,
 * the graph↔table toggle rendering the same runs, cost gated on the capability,
 * and a selected run opening the existing execution drawer.
 */

import { render, screen, fireEvent } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, opts?: Record<string, unknown>) =>
      opts ? `${key}:${JSON.stringify(opts)}` : key,
  }),
}));

vi.mock('@tanstack/react-router', () => ({
  Link: ({ children, ...props }: { children: React.ReactNode; to: string }) => (
    <a href={props.to}>{children}</a>
  ),
}));

// jsdom has no layout, so the virtualiser would window to zero rows. Render every
// row deterministically — windowing math is react-virtual's concern, not this test's.
vi.mock('@tanstack/react-virtual', () => ({
  useVirtualizer: ({ count }: { count: number }) => ({
    getTotalSize: () => count * 44,
    getVirtualItems: () =>
      Array.from({ length: count }, (_, i) => ({ index: i, start: i * 44, size: 44, key: i })),
    scrollToIndex: vi.fn(),
    measureElement: () => {},
  }),
}));

const { graphMock, liveMock, permsMock } = vi.hoisted(() => ({
  graphMock: vi.fn(),
  liveMock: vi.fn(),
  permsMock: vi.fn(),
}));

vi.mock('../../../api/correlations', () => ({
  useCorrelationGraph: graphMock,
  useCorrelationLive: liveMock,
}));
vi.mock('@/authorization/hooks/usePipelinePermissions', () => ({
  usePipelinePermissions: permsMock,
}));
vi.mock('../CorrelationCostPanel', () => ({
  CorrelationCostPanel: ({ correlationId }: { correlationId: string }) => (
    <div data-testid="cost-panel-stub">{correlationId}</div>
  ),
}));
vi.mock('../../ExecutionDetail', () => ({
  ExecutionDetail: ({ executionId }: { executionId: string }) => (
    <div data-testid="execution-detail-stub">{executionId}</div>
  ),
}));
vi.mock('../CorrelationGraphCanvas', () => ({
  CorrelationGraphCanvas: ({
    graph,
    onSelectExecution,
  }: {
    graph: { nodes: Array<{ executionId: string }> };
    onSelectExecution: (id: string) => void;
  }) => (
    <div data-testid="canvas-stub">
      {graph.nodes.map((n) => (
        <button key={n.executionId} onClick={() => onSelectExecution(n.executionId)}>
          {n.executionId}
        </button>
      ))}
    </div>
  ),
}));

import { CorrelationView } from '../CorrelationView';
import type { CorrelationGraph, CorrelationNode } from '../../../api/correlations';

function node(id: string, over: Partial<CorrelationNode> = {}): CorrelationNode {
  return {
    executionId: id,
    pipelineId: `p-${id}`,
    pipelineName: `Pipeline ${id}`,
    pipelineVersion: 1,
    status: 'succeeded',
    statusCategory: 'terminal_success',
    startTime: 1000,
    endTime: 2000,
    durationSeconds: 1,
    errorType: null,
    triggerSource: 'event',
    triggerDetailType: null,
    correlationQuality: 'event',
    causeResolution: 'none',
    causeExecutionId: null,
    causeNodeRunId: null,
    triggerDepth: 0,
    rootExecutionId: id,
    parentExecutionId: null,
    environmentSlug: 'dev',
    isTest: false,
    ...over,
  };
}

function graph(overrides: Partial<CorrelationGraph> = {}): CorrelationGraph {
  return {
    correlationId: 'corr-1',
    snapshotRevision: 'r1',
    nodes: [
      node('producer'),
      node('consumer', { causeResolution: 'resolved', causeExecutionId: 'producer' }),
    ],
    edges: [
      {
        fromExecutionId: 'producer',
        toExecutionId: 'consumer',
        kind: 'cause',
        viaNodeRunId: 'run-1',
        triggerDetailType: 'RepresentationRegistered',
      },
    ],
    roots: ['producer'],
    counts: {
      executions: 2,
      edges: 1,
      terminal: 2,
      byStatus: { succeeded: 2 },
      byStatusCategory: { terminal_success: 2 },
    },
    unresolvedEdges: 0,
    danglingCauses: [],
    truncated: false,
    graphComplete: true,
    final: true,
    ...overrides,
  };
}

function state(overrides: Record<string, unknown> = {}) {
  return {
    data: graph(),
    isLoading: false,
    error: null,
    refetch: vi.fn(),
    isFetching: false,
    ...overrides,
  };
}

describe('CorrelationView', () => {
  beforeEach(() => {
    graphMock.mockReset();
    liveMock.mockReset();
    permsMock.mockReset();
    graphMock.mockReturnValue(state());
    liveMock.mockReturnValue({
      isLive: true,
      status: 'live',
      refetching: false,
      showPausedIndicator: false,
    });
    permsMock.mockReturnValue({ canViewCosts: true });
  });

  it('renders a complete, final story with no notices', () => {
    render(<CorrelationView correlationId="corr-1" />);
    expect(screen.getByTestId('correlation-final')).toBeInTheDocument();
    expect(screen.queryByTestId('correlation-notices')).not.toBeInTheDocument();
    // A finished chain has nothing left to arrive, so it does not also say "Live".
    expect(screen.queryByTestId('correlation-live')).not.toBeInTheDocument();
    expect(screen.getByTestId('canvas-stub')).toBeInTheDocument();
  });

  it('says updates are live while the chain is still running', () => {
    graphMock.mockReturnValue(state({ data: graph({ final: false }) }));
    render(<CorrelationView correlationId="corr-1" />);
    expect(screen.getByTestId('correlation-live')).toBeInTheDocument();
  });

  it('opens a one-run chain as the table, and a longer one as the graph', () => {
    const one = graph({});
    graphMock.mockReturnValue(
      state({
        data: {
          ...one,
          nodes: one.nodes.slice(0, 1),
          edges: [],
          counts: { ...one.counts, executions: 1 },
        },
      })
    );
    render(<CorrelationView correlationId="corr-1" />);
    expect(screen.getByTestId('correlation-table')).toBeInTheDocument();
    expect(screen.queryByTestId('canvas-stub')).not.toBeInTheDocument();
  });

  it('says in words what the picture could not show', () => {
    graphMock.mockReturnValue(
      state({
        data: graph({
          truncated: true,
          unresolvedEdges: 2,
          danglingCauses: [{ executionId: 'consumer', causeExecutionId: 'gone' }],
          graphComplete: false,
        }),
      })
    );
    render(<CorrelationView correlationId="corr-1" />);
    expect(screen.getByTestId('correlation-notice-truncated')).toBeInTheDocument();
    expect(screen.getByTestId('correlation-notice-unresolved')).toHaveTextContent('"count":2');
    expect(screen.getByTestId('correlation-notice-dangling')).toHaveTextContent('"count":1');
  });

  it('labels a running story as in progress, never as complete', () => {
    graphMock.mockReturnValue(
      state({
        data: graph({
          nodes: [node('producer'), node('consumer', { status: 'running' })],
          counts: {
            executions: 2,
            edges: 1,
            terminal: 1,
            byStatus: { succeeded: 1, running: 1 },
            byStatusCategory: {},
          },
          final: false,
        }),
      })
    );
    render(<CorrelationView correlationId="corr-1" />);
    expect(screen.getByTestId('correlation-in-progress')).toHaveTextContent('"count":1');
    expect(screen.queryByTestId('correlation-final')).not.toBeInTheDocument();
  });

  it('shows the paused indicator when the socket is down', () => {
    liveMock.mockReturnValue({
      isLive: false,
      status: 'paused',
      refetching: true,
      showPausedIndicator: true,
    });
    // Only a chain still in progress has updates to miss.
    graphMock.mockReturnValue(state({ data: graph({ final: false }) }));
    render(<CorrelationView correlationId="corr-1" />);
    expect(screen.getByTestId('correlation-paused')).toBeInTheDocument();
  });

  it('switches to the table, which lists the same runs', () => {
    render(<CorrelationView correlationId="corr-1" initialView="table" />);
    expect(screen.queryByTestId('canvas-stub')).not.toBeInTheDocument();
    expect(screen.getByTestId('correlation-table')).toBeInTheDocument();
    expect(screen.getByTestId('correlation-row-producer')).toBeInTheDocument();
    expect(screen.getByTestId('correlation-row-consumer')).toHaveTextContent('Pipeline producer');
  });

  it('names the causing run by its pipeline, not its execution id', () => {
    render(<CorrelationView correlationId="corr-1" initialView="table" />);
    const startedBy = screen.getByTestId('correlation-started-by-consumer');
    expect(startedBy).toHaveTextContent('Pipeline producer');
    expect(startedBy.textContent).not.toBe('producer');
  });

  it('opens the causing run from the Started by cell', () => {
    render(<CorrelationView correlationId="corr-1" initialView="table" />);
    const startedBy = screen.getByTestId('correlation-started-by-consumer');
    fireEvent.click(startedBy.querySelector('button')!);
    expect(screen.getByTestId('execution-detail-stub')).toHaveTextContent('producer');
  });

  it('states an unresolved cause, a cause outside the chain and a root in words', () => {
    graphMock.mockReturnValue(
      state({
        data: graph({
          nodes: [
            node('root'),
            node('orphan', { causeResolution: 'unresolved' }),
            node('dangling', { causeResolution: 'resolved', causeExecutionId: 'gone' }),
          ],
          edges: [],
          roots: ['root', 'orphan', 'dangling'],
        }),
      })
    );
    render(<CorrelationView correlationId="corr-1" initialView="table" />);
    expect(screen.getByTestId('correlation-started-by-root')).toHaveTextContent(
      'PIPELINES.CORRELATIONS.TABLE.ROOT'
    );
    expect(screen.getByTestId('correlation-started-by-orphan')).toHaveTextContent(
      'PIPELINES.CORRELATIONS.CAUSE_UNRESOLVED_SHORT'
    );
    expect(screen.getByTestId('correlation-started-by-dangling')).toHaveTextContent(
      'PIPELINES.CORRELATIONS.TABLE.OUTSIDE_CHAIN'
    );
    expect(screen.getByTestId('correlation-started-by-dangling')).not.toHaveTextContent('gone');
  });

  it('gates the cost panel on the costs capability', () => {
    render(<CorrelationView correlationId="corr-1" />);
    expect(screen.getByTestId('cost-panel-stub')).toBeInTheDocument();

    permsMock.mockReturnValue({ canViewCosts: false });
    render(<CorrelationView correlationId="corr-2" />);
    expect(screen.queryByText('corr-2')).not.toBeInTheDocument();
  });

  it('opens the existing execution drawer for a selected run', () => {
    render(<CorrelationView correlationId="corr-1" />);
    expect(screen.queryByTestId('execution-detail-stub')).not.toBeInTheDocument();
    fireEvent.click(screen.getByText('consumer'));
    expect(screen.getByTestId('execution-detail-stub')).toHaveTextContent('consumer');
  });

  it('marks a deep-linked run without opening its panel over the chain', () => {
    // "View run chain" is pressed from that run's panel. Reopening the panel here
    // covered the chain, and its own "View run chain" led straight back.
    render(
      <CorrelationView correlationId="corr-1" initialExecutionId="producer" initialView="table" />
    );
    expect(screen.queryByTestId('execution-detail-stub')).not.toBeInTheDocument();
    expect(screen.getByTestId('correlation-row-producer')).toHaveAttribute('aria-selected', 'true');
  });

  it('reports an unknown story rather than an empty canvas', () => {
    graphMock.mockReturnValue(state({ data: undefined, error: new Error('404') }));
    render(<CorrelationView correlationId="nope" />);
    expect(screen.getByTestId('correlation-missing')).toHaveTextContent('nope');
  });
});
