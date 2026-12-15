/**
 * A recorded run must draw connected and left to right whatever the current
 * catalog knows. Seen live: with the catalog missing the run's node types (not
 * loaded, or a version since removed), every recorded edge named a handle the
 * node did not have, React Flow dropped them all, and the nodes stood alone.
 */
import { describe, it, expect, vi } from 'vitest';
import type React from 'react';
import { render } from '@testing-library/react';
import { ReactFlow, ReactFlowProvider, type Node, type Edge } from '@xyflow/react';

vi.mock('@/i18n', () => ({ useI18n: () => ({ t: (k: string) => k }) }));
vi.mock('@/features/layout', () => ({ useLeftMenuSidebarWidth: () => 0 }));
vi.mock('@tanstack/react-router', () => ({
  useNavigate: () => vi.fn(),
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
  useExecution: () => ({ data: { executionId: 'e1', status: 'succeeded' } }),
  useExecutionSnapshot: () => ({ data: SNAPSHOT, isLoading: false }),
  useExecutionTimeline: () => ({ data: [] }),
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
// Reads through the query client, which this suite does not mount.
vi.mock('@/features/pipelines/api/executions', () => ({ useBranchesTaken: () => new Map() }));
vi.mock('@/features/entities/api/assetTitles', () => ({ useAssetTitles: () => ({}) }));
vi.mock('../api/adjacentRunsHook', () => ({
  useAdjacentRuns: () => ({ located: true, olderUnknown: false, isLoading: false }),
}));
vi.mock('@/features/chat/dock', () => ({ useAgentDockVisible: () => false }));
vi.mock('../components/CanvasControls', () => ({ CanvasControls: () => null }));
vi.mock('../components/PlaybackClockBar', () => ({ PlaybackClockBar: () => null }));
vi.mock('../components/ReplayNodeDetail', () => ({ ReplayNodeDetail: () => null }));

import { ExecutionReplayCanvas } from '../components/ExecutionReplayCanvas';

describe('ExecutionReplayCanvas layout', () => {
  it('draws the run connected and left to right even when the catalog lacks its nodes', () => {
    void ReactFlow;
    void ReactFlowProvider;
    render(
      <ReactFlowProvider>
        <ExecutionReplayCanvas executionId="e1" />
      </ReactFlowProvider>
    );
    const ai = captured.nodes.filter((n) => n.type === 'aiNode');
    expect(ai).toHaveLength(3);
    // Left to right: three ranks, one row.
    expect(new Set(ai.map((n) => Math.round(n.position.x))).size).toBe(3);
    expect(new Set(ai.map((n) => Math.round(n.position.y))).size).toBe(1);
    // Every recorded edge survives, and names a handle its node now has.
    expect(captured.edges.map((e) => e.id).sort()).toEqual(['e1', 'e2']);
    type Cfg = { config: { inputs: { id: string }[]; outputs: { id: string }[] } };
    const handles = (id: string, dir: 'inputs' | 'outputs') =>
      (ai.find((n) => n.id === id)!.data as unknown as Cfg).config[dir].map((h) => h.id);
    expect(handles('n_a', 'outputs')).toContain('trigger');
    expect(handles('n_b', 'inputs')).toContain('source');
    expect(handles('n_b', 'outputs')).toContain('result');
  });
});
