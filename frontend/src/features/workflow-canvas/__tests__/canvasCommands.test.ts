/**
 * Canvas editing commands: undo/redo history, clipboard, connection reasons.
 */

import { describe, it, expect, beforeEach } from 'vitest';
import type { Edge } from '@xyflow/react';
import { useWorkflowStore } from '../store';
import { HISTORY_LIMIT } from '../store/workflowStore';
import type { HandleConfig, NodeConfig, NodeData } from '../types';
import type { WorkflowNode } from '../utils/connectionValidator';
import { explainConnection } from '../utils/connectionValidator';
import { extractSubgraph, materialise } from '../utils/clipboard';

const handle = (
  id: string,
  type: HandleConfig['type'],
  dataTypes: string[],
  extra = {}
): HandleConfig => ({
  id,
  type,
  label: id,
  dataTypes,
  ...extra,
});
const cfg = (
  type: string,
  inputs: HandleConfig[] = [],
  outputs: HandleConfig[] = []
): NodeConfig => ({
  type,
  label: type,
  category: 'flow' as NodeConfig['category'],
  color: '#000',
  icon: 'box',
  description: '',
  fields: [],
  inputs,
  outputs,
  dynamicOutputs: false,
  defaultDynamicOutputs: undefined,
});
const node = (id: string, config: NodeConfig, x = 0): WorkflowNode =>
  ({
    id,
    type: 'aiNode',
    position: { x, y: 0 },
    data: {
      nodeId: config.type,
      version: '1.0.0',
      type: config.type,
      label: config.label,
      config,
      fieldValues: {},
      status: 'idle',
    } as NodeData,
  }) as WorkflowNode;

const actions = () => useWorkflowStore.getState().actions;
const state = () => useWorkflowStore.getState();

describe('workflow store — undo / redo', () => {
  beforeEach(() => {
    actions().resetWorkflow();
  });

  it('every user-intent mutation is one undo step, and redo replays it', () => {
    actions().addNode(
      { nodeId: 'delay', version: '1.0.0', title: 'Delay', category: 'flow' },
      { x: 0, y: 0 }
    );
    expect(state().nodes).toHaveLength(1);
    expect(state().past).toHaveLength(1);

    actions().undo();
    expect(state().nodes).toHaveLength(0);
    expect(state().future).toHaveLength(1);

    actions().redo();
    expect(state().nodes).toHaveLength(1);
    expect(state().future).toHaveLength(0);
  });

  it('a new mutation after undo discards the redo branch', () => {
    actions().addNode(
      { nodeId: 'delay', version: '1.0.0', title: 'A', category: 'flow' },
      { x: 0, y: 0 }
    );
    actions().undo();
    actions().addNode(
      { nodeId: 'delay', version: '1.0.0', title: 'B', category: 'flow' },
      { x: 0, y: 0 }
    );
    expect(state().future).toHaveLength(0);
    expect(state().nodes[0].data.label).toBe('B');
  });

  it('checkpoints without a following mutation do not cost an undo press', () => {
    // A drag that starts and ends without moving, or a cancelled action,
    // checkpoints a graph identical to the current one. Undo must step past
    // those straight to the last real change.
    actions().addNode(
      { nodeId: 'delay', version: '1.0.0', title: 'A', category: 'flow' },
      { x: 0, y: 0 }
    );
    actions().checkpoint();
    actions().checkpoint();
    actions().undo();
    expect(state().nodes).toHaveLength(0);
  });

  it('undo restores edges with nodes and clears selection', () => {
    actions().addNode(
      { nodeId: 'a', version: '1.0.0', title: 'A', category: 'flow' },
      { x: 0, y: 0 }
    );
    actions().addNode(
      { nodeId: 'b', version: '1.0.0', title: 'B', category: 'flow' },
      { x: 200, y: 0 }
    );
    const [a, b] = state().nodes.map((n) => n.id);
    actions().addEdge({ id: 'e', source: a, target: b } as Edge);
    actions().setSelectedNodes([a]);
    actions().removeNodes([a]);
    expect(state().edges).toHaveLength(0);

    actions().undo();
    expect(state().nodes.map((n) => n.id)).toEqual([a, b]);
    expect(state().edges).toHaveLength(1);
    expect(state().selectedNodeIds).toEqual([]);
  });

  it('history is bounded', () => {
    for (let i = 0; i < HISTORY_LIMIT + 10; i++) {
      actions().addNode(
        { nodeId: 'delay', version: '1.0.0', title: `N${i}`, category: 'flow' },
        { x: i, y: 0 }
      );
    }
    expect(state().past.length).toBe(HISTORY_LIMIT);
  });

  it('undo marks the canvas dirty relative to the saved snapshot', () => {
    actions().addNode(
      { nodeId: 'delay', version: '1.0.0', title: 'A', category: 'flow' },
      { x: 0, y: 0 }
    );
    actions().markSaved();
    actions().addNode(
      { nodeId: 'delay', version: '1.0.0', title: 'B', category: 'flow' },
      { x: 0, y: 0 }
    );
    expect(state().isDirty).toBe(true);
    actions().undo();
    expect(state().isDirty).toBe(false);
  });

  it('addSubgraph is one step and selects what it added', () => {
    actions().addNode(
      { nodeId: 'a', version: '1.0.0', title: 'A', category: 'flow' },
      { x: 0, y: 0 }
    );
    const depth = state().past.length;
    actions().addSubgraph(
      [node('x', cfg('x')), node('y', cfg('y'))],
      [{ id: 'xy', source: 'x', target: 'y' } as Edge]
    );
    expect(state().past).toHaveLength(depth + 1);
    expect(state().selectedNodeIds.sort()).toEqual(['x', 'y']);
    expect(state().edges).toHaveLength(1);
    actions().undo();
    expect(state().nodes).toHaveLength(1);
  });
});

describe('clipboard', () => {
  it('copies the induced subgraph and materialises fresh ids with remapped edges and unique labels', () => {
    const nodes = [
      node('a', cfg('delay')),
      node('b', cfg('delay'), 200),
      node('c', cfg('other'), 400),
    ];
    const edges: Edge[] = [
      { id: 'ab', source: 'a', sourceHandle: 'out', target: 'b', targetHandle: 'in' },
      { id: 'bc', source: 'b', target: 'c' },
    ];
    const clip = extractSubgraph(nodes, edges, ['a', 'b']);
    expect(clip.nodes.map((n) => n.id)).toEqual(['a', 'b']);
    expect(clip.edges.map((e) => e.id)).toEqual(['ab']); // bc leaves the selection

    let i = 0;
    const out = materialise(clip, {
      existingLabels: ['delay', 'delay (2)'],
      offset: { x: 32, y: 32 },
      newId: () => `n${++i}`,
    });
    expect(out.nodes.map((n) => n.id)).toEqual(['n1', 'n2']);
    expect(out.nodes.map((n) => n.data.label)).toEqual(['delay (3)', 'delay (4)']);
    expect(out.nodes[0].position).toEqual({ x: 32, y: 32 });
    expect(out.edges[0]).toMatchObject({
      source: 'n1',
      target: 'n2',
      sourceHandle: 'out',
      targetHandle: 'in',
    });
    expect(out.edges[0].id).not.toBe('ab');
  });
});

describe('explainConnection', () => {
  const src = node('s', cfg('src', [], [handle('out', 'output', ['json'])]));
  const dst = node('d', cfg('dst', [handle('in', 'input', ['trigger'], { maxConnections: 1 })]));
  const dstJson = node('j', cfg('dstj', [handle('in', 'input', ['json'], { maxConnections: 1 })]));

  it('names a self-connection', () => {
    expect(
      explainConnection(
        { source: 's', sourceHandle: 'out', target: 's', targetHandle: 'in' },
        [src],
        []
      )
    ).toEqual({ kind: 'self' });
  });
  it('names a type mismatch with what was expected and what arrived', () => {
    const r = explainConnection(
      { source: 's', sourceHandle: 'out', target: 'd', targetHandle: 'in' },
      [src, dst],
      []
    );
    expect(r).toEqual({ kind: 'type', targetLabel: 'in', expected: ['trigger'], got: ['json'] });
  });
  it('names a full input with its capacity', () => {
    const edges: Edge[] = [{ id: 'x', source: 'other', target: 'j', targetHandle: 'in' }];
    const r = explainConnection(
      { source: 's', sourceHandle: 'out', target: 'j', targetHandle: 'in' },
      [src, dstJson],
      edges
    );
    expect(r).toEqual({ kind: 'full', targetLabel: 'in', max: 1 });
  });
  it('is null when the connection is allowed', () => {
    expect(
      explainConnection(
        { source: 's', sourceHandle: 'out', target: 'j', targetHandle: 'in' },
        [src, dstJson],
        []
      )
    ).toBeNull();
  });
});
