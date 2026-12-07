/**
 * Deleting and dissolving a block.
 *
 * A block is a view over its members, so "delete the block" means delete the
 * members — every one of them, and every edge touching them, including the
 * internal edges a collapsed block does not draw — in ONE undo step. Ungroup is
 * the other half: keep the nodes, drop the grouping. And a copied block must
 * become a NEW block rather than more members of the original.
 */

import { describe, it, expect, beforeEach } from 'vitest';
import type { Edge } from '@xyflow/react';
import { useWorkflowStore } from '../store';
import { extractSubgraph, materialise } from '../utils/clipboard';
import { deriveBlockGroups, type GroupableNode } from '../utils/blockGrouping';
import type { WorkflowNode } from '../utils/connectionValidator';

const node = (id: string, x: number, block?: string): WorkflowNode =>
  ({
    id,
    type: 'aiNode',
    position: { x, y: 100 },
    data: {
      nodeId: 'wait-for-async-job',
      version: '1.0.0',
      type: 'wait-for-async-job',
      label: id,
      alias: id,
      config: { inputs: [{ id: 'in' }], outputs: [{ id: 'out' }] },
      fieldValues: {},
      status: 'idle',
      ...(block
        ? {
            blockInstanceId: block,
            sourceBlockId: 'async-align-words',
            sourceBlockVersion: '1.0.0',
          }
        : {}),
    },
  }) as unknown as WorkflowNode;

const TRIGGER = node('trig', 0);
const A = node('a', 300, 'inst-1');
const B = node('b', 600, 'inst-1');
const C = node('c', 900, 'inst-1');
const SINK = node('sink', 1200);
const EDGES: Edge[] = [
  { id: 'in', source: 'trig', sourceHandle: 'out', target: 'a', targetHandle: 'in' },
  { id: 'ab', source: 'a', sourceHandle: 'out', target: 'b', targetHandle: 'in' },
  { id: 'bc', source: 'b', sourceHandle: 'out', target: 'c', targetHandle: 'in' },
  { id: 'out', source: 'c', sourceHandle: 'out', target: 'sink', targetHandle: 'in' },
];

const state = () => useWorkflowStore.getState();

beforeEach(() => {
  state().actions.setNodes([TRIGGER, A, B, C, SINK] as never);
  state().actions.setEdges(EDGES);
});

describe('removeBlock', () => {
  it('removes every member and every edge touching them, and nothing else', () => {
    state().actions.removeBlock('inst-1');
    expect(state().nodes.map((n) => n.id)).toEqual(['trig', 'sink']);
    // Boundary AND internal edges go — a collapsed block draws only the boundary.
    expect(state().edges).toEqual([]);
  });

  it('is one undo step', () => {
    state().actions.removeBlock('inst-1');
    state().actions.undo();
    expect(state().nodes.map((n) => n.id)).toEqual(['trig', 'a', 'b', 'c', 'sink']);
    expect(state().edges.map((e) => e.id)).toEqual(['in', 'ab', 'bc', 'out']);
  });

  it('an unknown block is a no-op, not an error', () => {
    state().actions.removeBlock('nope');
    expect(state().nodes).toHaveLength(5);
  });
});

describe('ungroupBlock', () => {
  it('keeps the nodes and edges and drops only the grouping', () => {
    state().actions.ungroupBlock('inst-1');
    expect(state().nodes.map((n) => n.id)).toEqual(['trig', 'a', 'b', 'c', 'sink']);
    expect(state().edges).toHaveLength(4);
    for (const n of state().nodes) {
      expect(n.data.blockInstanceId).toBeUndefined();
      expect(n.data.sourceBlockId).toBeUndefined();
    }
    expect(deriveBlockGroups(state().nodes as unknown as GroupableNode[])).toEqual([]);
  });

  it("keeps each member's configuration and alias", () => {
    state().actions.ungroupBlock('inst-1');
    const a = state().nodes.find((n) => n.id === 'a')!;
    expect(a.data.alias).toBe('a');
    expect(a.data.nodeId).toBe('wait-for-async-job');
  });

  it('is one undo step', () => {
    state().actions.ungroupBlock('inst-1');
    state().actions.undo();
    expect(state().nodes.filter((n) => n.data.blockInstanceId === 'inst-1')).toHaveLength(3);
  });
});

describe('a duplicated block is a NEW block', () => {
  it('gets its own instance id, so it does not merge into the original', () => {
    const clip = extractSubgraph(state().nodes, state().edges, ['a', 'b', 'c']);
    let i = 0;
    const { nodes } = materialise(clip, {
      existingLabels: state().nodes.map((n) => n.data.label),
      existingAliases: state().nodes.map((n) => n.data.alias as string),
      newId: () => `id${i++}`,
    });
    const instances = new Set(nodes.map((n) => n.data.blockInstanceId));
    expect(instances.size).toBe(1);
    expect(instances.has('inst-1')).toBe(false);

    state().actions.addSubgraph(nodes, []);
    const groups = deriveBlockGroups(state().nodes as unknown as GroupableNode[]);
    expect(groups).toHaveLength(2);
    expect(groups.map((g) => g.memberIds.length)).toEqual([3, 3]);
  });

  it('copying two blocks at once yields two blocks, not one', () => {
    state().actions.setNodes([A, B, node('x', 0, 'inst-2'), node('y', 0, 'inst-2')] as never);
    const clip = extractSubgraph(state().nodes, [], ['a', 'b', 'x', 'y']);
    const { nodes } = materialise(clip, { existingLabels: [], existingAliases: [] });
    expect(new Set(nodes.map((n) => n.data.blockInstanceId)).size).toBe(2);
  });
});

describe('deleting a collapsed block with the Delete key', () => {
  it('strands no internal edges in the store', async () => {
    // What React Flow does on Delete with the proxy selected: its select change
    // selects the (hidden) members, then it emits `remove` for them — and only
    // for the edges it DRAWS, which for a collapsed block is just the boundary.
    const { useWorkflowCanvas } = await import('../hooks/useWorkflowCanvas');
    const { renderHook } = await import('@testing-library/react');
    const { result } = renderHook(() => useWorkflowCanvas());
    result.current.onNodesChange([
      { type: 'remove', id: 'a' },
      { type: 'remove', id: 'b' },
      { type: 'remove', id: 'c' },
    ]);
    expect(state().nodes.map((n) => n.id)).toEqual(['trig', 'sink']);
    expect(state().edges).toEqual([]);
  });
});
