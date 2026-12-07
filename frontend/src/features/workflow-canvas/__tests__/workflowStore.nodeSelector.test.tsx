/**
 * workflowStore — a node subscribes to ITS node, and drag frames stay cheap.
 *
 * Measured on a compiled build, dragging ONE node of an 18-node pipeline for
 * 40 pointer steps: every AINode re-rendered on every frame (530 AINode renders
 * in 58 commits) because each node subscribed to the whole `nodes` array just to
 * look up the connection-drag source port. The store also re-serialized the
 * whole graph (`computeStateHash`) on each of those frames to recompute
 * `isDirty`, a boolean that only needs to settle when the drag ends.
 */
import { act, renderHook } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { useWorkflowNode, useWorkflowStore } from '../store';
import type { WorkflowNode } from '../utils/connectionValidator';

const node = (id: string, x = 0): WorkflowNode =>
  ({
    id,
    type: 'aiNode',
    position: { x, y: 0 },
    data: { label: id, config: { outputs: [{ id: `${id}-out`, type: 'asset' }] } },
  }) as unknown as WorkflowNode;

describe('useWorkflowNode', () => {
  beforeEach(() => {
    useWorkflowStore.setState({ nodes: [node('a'), node('b')], edges: [], isDirty: false });
  });

  it('does not notify a node subscriber when a different node moves', () => {
    const renders = vi.fn();
    const { result } = renderHook(() => {
      renders();
      return useWorkflowNode('a');
    });
    const before = renders.mock.calls.length;
    const a = result.current;

    act(() => useWorkflowStore.getState().actions.updateNodePosition('b', { x: 50, y: 0 }));
    act(() => useWorkflowStore.getState().actions.updateNodePosition('b', { x: 60, y: 0 }));

    expect(renders.mock.calls.length).toBe(before);
    expect(result.current).toBe(a);
  });

  it('notifies when its own node changes and returns null for an unknown id', () => {
    const { result } = renderHook(() => useWorkflowNode('a'));
    act(() => useWorkflowStore.getState().actions.updateNodePosition('a', { x: 9, y: 9 }));
    expect(result.current?.position).toEqual({ x: 9, y: 9 });
    const none = renderHook(() => useWorkflowNode(null));
    expect(none.result.current).toBeNull();
  });
});

describe('in-flight drag frames', () => {
  beforeEach(() => {
    const nodes = [node('a'), node('b')];
    useWorkflowStore.setState({ nodes, edges: [], isDirty: false });
    useWorkflowStore.getState().actions.markSaved();
  });

  it('moves the node without re-serializing the graph, then settles dirtiness at drag end', () => {
    const stringify = vi.spyOn(JSON, 'stringify');
    const { actions } = useWorkflowStore.getState();
    const moved = [{ ...node('a', 5) }, node('b')];
    act(() => actions.setNodesInFlight(moved));
    expect(useWorkflowStore.getState().nodes[0].position.x).toBe(5);
    expect(stringify).not.toHaveBeenCalled();
    // The flag is left for the drag-end commit to decide.
    expect(useWorkflowStore.getState().isDirty).toBe(false);

    act(() => actions.setNodes([{ ...node('a', 7) }, node('b')]));
    expect(useWorkflowStore.getState().isDirty).toBe(true);
    stringify.mockRestore();
  });

  it('a drag that returns to the saved position ends clean', () => {
    const { actions } = useWorkflowStore.getState();
    act(() => actions.setNodesInFlight([{ ...node('a', 30) }, node('b')]));
    act(() => actions.setNodes([node('a'), node('b')]));
    expect(useWorkflowStore.getState().isDirty).toBe(false);
  });
});
