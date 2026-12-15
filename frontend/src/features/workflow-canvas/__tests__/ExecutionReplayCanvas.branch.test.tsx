/**
 * A run through a conditional step, drawn once and readable.
 *
 * Seen live on a pipeline with a four-rule branch: every branch output was drawn
 * twice — once from the edges that named it (`branch_mezzanine`), once from the
 * node's own rules (by label) — which made the node tall enough to cover the step
 * below it. And nothing on the canvas said which branch the run had taken.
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
      {
        instanceId: 'n_trigger',
        nodeType: 'some-trigger',
        category: 'trigger',
        version: '1.0.0',
        alias: 'trigger',
        position: { x: 0, y: 0 },
        configuration: {},
      },
      {
        instanceId: 'n_route',
        nodeType: 'conditional-branch',
        category: 'flow',
        version: '1.0.0',
        alias: 'route',
        position: { x: 200, y: 0 },
        configuration: {
          branches: [
            { id: 'mezz', label: 'Needs a mezzanine' },
            { id: 'audio', label: 'Audio only' },
          ],
        },
      },
      {
        instanceId: 'n_mezz',
        nodeType: 'worker',
        version: '1.0.0',
        alias: 'mezz',
        position: { x: 400, y: 0 },
        configuration: {},
      },
      {
        instanceId: 'n_audio',
        nodeType: 'worker',
        version: '1.0.0',
        alias: 'audio',
        position: { x: 400, y: 200 },
        configuration: {},
      },
    ],
    edges: [
      {
        id: 'e_in',
        source: 'n_trigger',
        sourceHandle: 'trigger',
        target: 'n_route',
        targetHandle: 'input',
      },
      {
        id: 'e_mezz',
        source: 'n_route',
        sourceHandle: 'branch_mezz',
        target: 'n_mezz',
        targetHandle: 'source',
      },
      {
        id: 'e_audio',
        source: 'n_route',
        sourceHandle: 'branch_audio',
        target: 'n_audio',
        targetHandle: 'source',
      },
    ],
    settings: {},
  },
};

/** The run took the first branch; the second branch's step never ran. */
const TIMELINE = [
  { executionId: 'e1', stepName: 'route', attempt: 0, status: 'succeeded', attemptCount: 1 },
  { executionId: 'e1', stepName: 'mezz', attempt: 0, status: 'succeeded', attemptCount: 1 },
];

const CATALOG = [
  {
    nodeId: 'conditional-branch',
    title: 'Conditional Branch',
    category: 'flow',
    latestVersion: '1.0.0',
    connections: {
      inputs: [{ name: 'input', kinds: ['any'] }],
      outputs: [{ name: 'default', kinds: ['any'], label: 'Default' }],
      dynamic_outputs: {
        enabled: true,
        mode: 'field_driven',
        source_field: 'branches',
        output_template: {
          name_prefix: 'branch_',
          name_from: 'id',
          types: ['any'],
          label_from: 'label',
        },
        min_outputs: 1,
        max_outputs: 20,
        static_outputs: ['default'],
      },
    },
  },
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
vi.mock('../api/nodeHooks', () => ({ useNodes: () => ({ data: CATALOG, isLoading: false }) }));
vi.mock('@/features/pipelines', () => ({
  useExecution: () => ({ data: { executionId: 'e1', pipelineId: 'p1', status: 'succeeded' } }),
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
const { branchesMock } = vi.hoisted(() => ({ branchesMock: vi.fn() }));
vi.mock('@/features/pipelines/api/executions', () => ({
  useBranchesTaken: (...args: unknown[]) => branchesMock(...args),
}));
vi.mock('@/features/entities/api/assetTitles', () => ({ useAssetTitles: () => ({}) }));
vi.mock('../api/adjacentRunsHook', () => ({
  useAdjacentRuns: () => ({ located: true, olderUnknown: false, isLoading: false }),
}));
vi.mock('@/features/chat/dock', () => ({ useAgentDockVisible: () => false }));
vi.mock('../components/CanvasControls', () => ({ CanvasControls: () => null }));
vi.mock('../components/PlaybackClockBar', () => ({ PlaybackClockBar: () => null }));
vi.mock('../components/ReplayNodeDetail', () => ({ ReplayNodeDetail: () => null }));

import { ExecutionReplayCanvas } from '../components/ExecutionReplayCanvas';

function draw() {
  void ReactFlow;
  render(
    <ReactFlowProvider>
      <ExecutionReplayCanvas executionId="e1" />
    </ReactFlowProvider>
  );
  const node = (id: string) => captured.nodes.find((n) => n.id === id)!;
  const edge = (id: string) => captured.edges.find((e) => e.id === id)!;
  return { node, edge };
}

describe('ExecutionReplayCanvas through a conditional step', () => {
  it('draws each branch output once, under its label', () => {
    branchesMock.mockReturnValue(new Map());
    const { node } = draw();
    type Data = {
      config: { outputs: { id: string }[] };
      dynamicOutputs: { id: string; label: string }[];
    };
    const data = node('n_route').data as unknown as Data;
    // The recorded edges name `branch_mezz` and `branch_audio`; the node's rules
    // generate the same two. Only the generated ones are drawn.
    expect(data.config.outputs.map((o) => o.id)).toEqual(['default']);
    expect(data.dynamicOutputs).toEqual([
      expect.objectContaining({ id: 'branch_mezz', label: 'Needs a mezzanine' }),
      expect.objectContaining({ id: 'branch_audio', label: 'Audio only' }),
    ]);
  });

  it('asks which branch was taken only for the conditional step', () => {
    branchesMock.mockReturnValue(new Map());
    draw();
    expect(branchesMock).toHaveBeenLastCalledWith('p1', 'e1', ['route']);
  });

  it('draws the branch taken heavier and the one not taken faded', () => {
    branchesMock.mockReturnValue(new Map([['route', 'branch_mezz']]));
    const { edge } = draw();
    expect(edge('e_mezz').style).toMatchObject({ strokeWidth: 3 });
    expect(edge('e_mezz').data).toMatchObject({ branchTaken: true });
    expect(edge('e_audio').style).toMatchObject({ opacity: 0.45 });
    expect(edge('e_audio').data).toMatchObject({ branchTaken: false });
  });

  it('fades a step the finished run never reached, but never the trigger', () => {
    branchesMock.mockReturnValue(new Map([['route', 'branch_mezz']]));
    const { node } = draw();
    expect(node('n_audio').style).toMatchObject({ opacity: 0.45 });
    expect(node('n_mezz').style?.opacity).toBeUndefined();
    // The trigger has no step row either; it started the run.
    expect(node('n_trigger').style?.opacity).toBeUndefined();
  });
});
