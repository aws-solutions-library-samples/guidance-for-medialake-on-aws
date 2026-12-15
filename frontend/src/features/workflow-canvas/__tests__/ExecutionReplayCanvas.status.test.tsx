/**
 * A failed Parallel leaves ONE failed step and any number of steps Step Functions
 * merely stopped. The canvas must tell them apart: the failed one is marked and
 * red, the stopped ones are their own state, and the wave box says how many of
 * each. Folding both into one red state sent the reader hunting through every
 * red node for the one that mattered.
 */
import { describe, it, expect, vi } from 'vitest';
import type React from 'react';
import { act, render, screen } from '@testing-library/react';
import { ReactFlowProvider, type Node, type Edge } from '@xyflow/react';

vi.mock('@/i18n', () => ({ useI18n: () => ({ t: (k: string) => k }) }));
vi.mock('@/features/layout', () => ({ useLeftMenuSidebarWidth: () => 0 }));
const { navigateMock, panel, adjacentMock, dockVisible } = vi.hoisted(() => ({
  navigateMock: vi.fn(),
  // Whether the assistant box is showing at the foot of the page.
  dockVisible: { value: false },
  // The runs either side of this one; none unless a test says otherwise.
  adjacentMock: vi.fn(),
  // The latest props the (mocked) step panel was rendered with.
  panel: { props: null as null | Record<string, unknown> },
}));
vi.mock('@tanstack/react-router', () => ({
  useNavigate: () => navigateMock,
  Link: (p: { children?: React.ReactNode }) => <a>{p.children}</a>,
}));

const SNAPSHOT = {
  executionId: 'e1',
  pipelineId: 'p1',
  pipelineVersion: 1,
  isAsRan: true,
  configuration: {
    nodes: [
      // Stored top-to-bottom on purpose: replay must not keep this.
      {
        instanceId: 'n_a',
        nodeType: 'gone-trigger',
        version: '1.0.0',
        alias: 'a',
        position: { x: 0, y: 0 },
        configuration: {},
      },
      {
        instanceId: 'n_b',
        nodeType: 'gone-worker',
        version: '1.0.0',
        alias: 'b',
        position: { x: 0, y: 300 },
        configuration: {},
      },
      {
        instanceId: 'n_c',
        nodeType: 'gone-worker',
        version: '1.0.0',
        alias: 'c',
        position: { x: 0, y: 600 },
        configuration: {},
      },
    ],
    edges: [
      { id: 'e1', source: 'n_a', sourceHandle: 'trigger', target: 'n_b', targetHandle: 'source' },
      { id: 'e2', source: 'n_b', sourceHandle: 'result', target: 'n_c', targetHandle: 'source' },
    ],
    settings: {},
  },
};

const step = (stepName: string, status: string, endTime: string) => ({
  stepName,
  status,
  attempt: 0,
  attemptCount: 1,
  endTime,
});
const TIMELINE = [
  step('a', 'failed', '2026-08-08T10:00:05Z'),
  step('b', 'aborted', '2026-08-08T10:00:05Z'),
  step('c', 'succeeded', '2026-08-08T10:00:02Z'),
  { ...step('Wave_1', 'failed', '2026-08-08T10:00:05Z'), isWave: true, waveMembers: ['a', 'b'] },
];

let captured: { nodes: Node[]; edges: Edge[] } = { nodes: [], edges: [] };
vi.mock('@xyflow/react', async () => {
  const actual = await vi.importActual<typeof import('@xyflow/react')>('@xyflow/react');
  return {
    ...actual,
    ReactFlow: (props: { nodes: Node[]; edges: Edge[] }) => {
      captured = { nodes: props.nodes, edges: props.edges };
      return <div data-testid="rf" />;
    },
    MiniMap: () => null,
    Background: () => null,
  };
});
vi.mock('../api/nodeHooks', () => ({ useNodes: () => ({ data: [], isLoading: false }) }));
vi.mock('@/features/pipelines', () => ({
  useExecution: () => ({
    data: { executionId: 'e1', pipelineId: 'p1', status: 'failed', failedStateName: 'a' },
  }),
  useExecutionSnapshot: () => ({ data: SNAPSHOT, isLoading: false }),
  useExecutionTimeline: () => ({ data: TIMELINE }),
  PipelineRunsDock: () => null,
  RedriveDialog: () => null,
  AbortDialog: () => null,
  isRunTerminal: () => true,
  StatusPill: () => null,
  StepInspector: () => null,
  mediaKindFromUrl: () => 'unknown',
}));
vi.mock('@/features/pipelines/api/playback', () => ({
  usePlaybackState: () => ({ data: undefined }),
  usePlaybackEvents: () => ({ data: undefined }),
  flattenPlaybackEvents: () => [],
}));
// Which branch a conditional step took, and the input asset's title: both are
// reads through the query client, which this suite does not mount.
vi.mock('@/features/pipelines/api/executions', () => ({ useBranchesTaken: () => new Map() }));
vi.mock('@/features/entities/api/assetTitles', () => ({ useAssetTitles: () => ({}) }));
vi.mock('../api/adjacentRunsHook', () => ({ useAdjacentRuns: adjacentMock }));
vi.mock('@/features/chat/dock', () => ({ useAgentDockVisible: () => dockVisible.value }));
vi.mock('../components/CanvasControls', () => ({ CanvasControls: () => null }));
vi.mock('../components/PlaybackClockBar', () => ({ PlaybackClockBar: () => null }));
vi.mock('../components/ReplayNodeDetail', () => ({
  ReplayNodeDetail: (props: Record<string, unknown>) => {
    panel.props = props;
    return null;
  },
}));

import { ExecutionReplayCanvas } from '../components/ExecutionReplayCanvas';

adjacentMock.mockReturnValue({ located: true, olderUnknown: false, isLoading: false });

describe('ExecutionReplayCanvas failed parallel run', () => {
  const render_ = () => {
    render(
      <ReactFlowProvider>
        <ExecutionReplayCanvas executionId="e1" />
      </ReactFlowProvider>
    );
    const byAlias = (alias: string) =>
      captured.nodes.find((n) => (n.data as Record<string, unknown>).__replayAlias === alias)!
        .data as unknown as {
        status: string;
        replayMeta: { rootFailure?: boolean; stoppedBy?: string };
      };
    return byAlias;
  };

  it('keeps the step that failed apart from the step that was only stopped', () => {
    const byAlias = render_();
    expect(byAlias('a').status).toBe('error');
    expect(byAlias('b').status).toBe('aborted');
    expect(byAlias('c').status).toBe('success');
  });

  it('marks only the failing step as where the run failed', () => {
    const byAlias = render_();
    expect(byAlias('a').replayMeta.rootFailure).toBe(true);
    expect(byAlias('b').replayMeta.rootFailure).toBe(false);
    expect(byAlias('c').replayMeta.rootFailure).toBe(false);
  });

  it('tells a stopped step which step stopped it', () => {
    const byAlias = render_();
    expect(byAlias('b').replayMeta.stoppedBy).toBeTruthy();
    expect(byAlias('a').replayMeta.stoppedBy).toBeUndefined();
  });

  describe('moving between runs', () => {
    it('goes to the older and the newer run, leaving the live flag to the run record', () => {
      adjacentMock.mockReturnValue({
        older: { executionId: 'e0' },
        newer: { executionId: 'e2' },
        located: true,
        olderUnknown: false,
        isLoading: false,
      });
      render(
        <ReactFlowProvider>
          <ExecutionReplayCanvas executionId="e1" />
        </ReactFlowProvider>
      );
      navigateMock.mockClear();

      act(() => screen.getByTestId('run-older').click());
      expect(navigateMock).toHaveBeenLastCalledWith(
        expect.objectContaining({ search: { executionId: 'e0' } })
      );
      act(() => screen.getByTestId('run-newer').click());
      expect(navigateMock).toHaveBeenLastCalledWith(
        expect.objectContaining({ search: { executionId: 'e2' } })
      );
    });

    it('offers nothing for a run with no neighbours', () => {
      adjacentMock.mockReturnValue({
        located: true,
        olderUnknown: false,
        isLoading: false,
      });
      render(
        <ReactFlowProvider>
          <ExecutionReplayCanvas executionId="e1" />
        </ReactFlowProvider>
      );
      expect(screen.queryByTestId('run-neighbours')).not.toBeInTheDocument();
    });

    it('explains the unusual outcomes of this run', () => {
      render(
        <ReactFlowProvider>
          <ExecutionReplayCanvas executionId="e1" />
        </ReactFlowProvider>
      );
      // The run has a failed step and a stopped one.
      const entries = screen.getAllByTestId('run-legend-entry').map((el) => el.textContent);
      expect(entries).toHaveLength(2);
      expect(entries.join(' ')).toContain('CANVAS.EXECUTION.LEGEND.FAILED');
      expect(entries.join(' ')).toContain('CANVAS.EXECUTION.LEGEND.ABORTED');
    });
  });

  describe('the step panel and the address', () => {
    type PanelProps = {
      detail: { stepName?: string; status?: string } | null;
      onSelectStep: (stepName: string) => void;
      onTabChange: (tabId: string) => void;
      onClose: () => void;
    };
    const props = () => panel.props as unknown as PanelProps;
    const lastSearch = () =>
      (navigateMock.mock.calls[navigateMock.mock.calls.length - 1][0] as { search: unknown })
        .search;

    it('opens the step an Upstream link names and writes it to the address', () => {
      render_();
      navigateMock.mockClear();
      expect(props().detail).toBeNull();

      act(() => props().onSelectStep('c'));

      expect(props().detail).toMatchObject({ stepName: 'c', status: 'succeeded' });
      expect(lastSearch()).toMatchObject({ executionId: 'e1', step: 'c' });
    });

    it('writes the chosen tab to the address, so the view can be shared', () => {
      render_();
      act(() => props().onSelectStep('a'));
      act(() => props().onTabChange('logs'));
      expect(lastSearch()).toMatchObject({ executionId: 'e1', step: 'a', tab: 'logs' });
    });

    it('clears the address when the panel closes', () => {
      render_();
      act(() => props().onSelectStep('a'));
      act(() => props().onClose());
      expect(props().detail).toBeNull();
      expect(lastSearch()).toEqual({ executionId: 'e1', step: undefined, tab: undefined });
    });

    it('ignores a link to a step this run does not have', () => {
      render_();
      navigateMock.mockClear();
      act(() => props().onSelectStep('nope'));
      expect(props().detail).toBeNull();
      expect(navigateMock).not.toHaveBeenCalled();
    });
  });

  it('lays the run bar and the run actions out in one row, so they cannot overlap', () => {
    render_();
    const row = screen.getByTestId('run-top-row');
    expect(row).toContainElement(screen.getByTestId('run-bar'));
    expect(row).toContainElement(screen.getByTestId('run-actions'));
    // The bar shrinks and wraps; the actions keep their width.
    expect(screen.getByTestId('run-bar').className).toContain('min-w-0');
    expect(screen.getByTestId('run-actions').className).toContain('shrink-0');
  });

  describe('the assistant box', () => {
    const renderWithDock = (visible: boolean) => {
      dockVisible.value = visible;
      try {
        render(
          <ReactFlowProvider>
            <ExecutionReplayCanvas executionId="e1" />
          </ReactFlowProvider>
        );
      } finally {
        dockVisible.value = false;
      }
    };

    it('lifts the time bar and the legend above the assistant box when it shows', () => {
      renderWithDock(true);
      expect(screen.getByTestId('canvas-transport').style.bottom).toBe('6rem');
      expect(screen.getByTestId('run-legend').style.bottom).toBe('6rem');
    });

    it('leaves them at the foot of the canvas when it is hidden', () => {
      renderWithDock(false);
      expect(screen.getByTestId('canvas-transport').style.bottom).toBe('');
      expect(screen.getByTestId('run-legend').style.bottom).toBe('');
    });
  });

  it('rolls the members up onto the wave box', () => {
    render_();
    const wave = captured.nodes.find((n) => n.type === 'waveGroup');
    expect(wave).toBeDefined();
    expect((wave!.data as { counts: unknown }).counts).toEqual({
      failed: 1,
      timedOut: 0,
      aborted: 1,
    });
  });
});
