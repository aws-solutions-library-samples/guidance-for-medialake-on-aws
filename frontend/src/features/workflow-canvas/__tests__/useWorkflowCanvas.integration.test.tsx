/**
 * useWorkflowCanvas integration test — verifies that the hook's wired
 * `isValidConnection` callback rejects the invariants called out in the
 * pipeline-system-implementation spec (trigger → json mismatch, self
 * connections, maxConnections).
 *
 * Instead of driving React Flow through user-event drag simulation (which
 * is unreliable in jsdom), we render the hook via React Testing Library's
 * `renderHook`, seed the Zustand store with representative nodes and edges,
 * and invoke the returned `isValidConnection` with fake `Connection`
 * payloads. This is the spec-sanctioned narrower alternative noted in
 * Task 1.5.
 */

import { describe, it, expect, beforeEach } from 'vitest';
import { act, renderHook } from '@testing-library/react';
import type { Connection } from '@xyflow/react';

import { useWorkflowCanvas } from '../hooks';
import { useWorkflowStore } from '../store';
import type { HandleConfig, NodeConfig, NodeData } from '../types';

// Fixtures

/** Minimal handle helper. */
const handle = (
  id: string,
  type: HandleConfig['type'],
  dataTypes: string[],
  extra: Partial<HandleConfig> = {}
): HandleConfig => ({ id, type, label: id, dataTypes, ...extra });

/** Minimal NodeConfig with explicit inputs/outputs. */
const nodeConfig = (type: string, inputs: HandleConfig[], outputs: HandleConfig[]): NodeConfig => ({
  type,
  label: type,
  category: 'Data',
  color: '#6366f1',
  icon: 'box',
  description: '',
  fields: [],
  inputs,
  outputs,
  dynamicOutputs: false,
  defaultDynamicOutputs: undefined,
});

/** Minimal NodeData factory. */
const nodeData = (nodeId: string, version: string, config: NodeConfig): NodeData => ({
  nodeId,
  version,
  type: nodeId,
  label: config.label,
  config,
  fieldValues: {},
  status: 'idle',
});

// Tests

describe('useWorkflowCanvas — wired isValidConnection', () => {
  beforeEach(() => {
    // Reset the store so each test starts clean.
    useWorkflowStore.setState({
      nodes: [],
      edges: [],
      selectedNodeIds: [],
    });
  });

  /**
   * The hook must expose an `isValidConnection` function.
   */
  it('exposes an isValidConnection callback through its return value', () => {
    const { result } = renderHook(() => useWorkflowCanvas());
    expect(typeof result.current.isValidConnection).toBe('function');
  });

  /**
   * A trigger output cannot connect to a json input. By design the trigger
   * type is only compatible with `trigger` and `any` — so the wired
   * callback MUST reject this, which would prevent ReactFlow from adding
   * the edge.
   */
  it('rejects a trigger→json connection (incompatible types)', () => {
    const triggerNode = {
      id: 'trigger-node',
      type: 'aiNode',
      position: { x: 0, y: 0 },
      data: nodeData(
        'manual-trigger',
        'v1.0.0',
        nodeConfig('manual-trigger', [], [handle('out', 'trigger', ['trigger'])])
      ),
    };
    const jsonNode = {
      id: 'json-node',
      type: 'aiNode',
      position: { x: 300, y: 0 },
      data: nodeData(
        'json-consumer',
        'v1.0.0',
        nodeConfig('json-consumer', [handle('in', 'input', ['json'])], [])
      ),
    };

    useWorkflowStore.setState({ nodes: [triggerNode, jsonNode], edges: [] });

    const { result } = renderHook(() => useWorkflowCanvas());
    const conn: Connection = {
      source: 'trigger-node',
      target: 'json-node',
      sourceHandle: 'out',
      targetHandle: 'in',
    };
    expect(result.current.isValidConnection(conn)).toBe(false);
  });

  /**
   * The wired callback MUST accept a valid trigger→trigger connection —
   * the aim of the check is to reject *invalid* connections without
   * over-blocking valid ones.
   */
  it('accepts a compatible trigger→trigger connection', () => {
    const sourceNode = {
      id: 'src',
      type: 'aiNode',
      position: { x: 0, y: 0 },
      data: nodeData(
        'manual-trigger',
        'v1.0.0',
        nodeConfig('manual-trigger', [], [handle('out', 'trigger', ['trigger'])])
      ),
    };
    const targetNode = {
      id: 'dst',
      type: 'aiNode',
      position: { x: 300, y: 0 },
      data: nodeData(
        'trigger-consumer',
        'v1.0.0',
        nodeConfig('trigger-consumer', [handle('in', 'trigger', ['trigger'])], [])
      ),
    };

    useWorkflowStore.setState({ nodes: [sourceNode, targetNode], edges: [] });

    const { result } = renderHook(() => useWorkflowCanvas());
    const conn: Connection = {
      source: 'src',
      target: 'dst',
      sourceHandle: 'out',
      targetHandle: 'in',
    };
    expect(result.current.isValidConnection(conn)).toBe(true);
  });

  /**
   * Self-connections (source === target) are never allowed.
   */
  it('rejects a self-connection even when handle types match', () => {
    const node = {
      id: 'self',
      type: 'aiNode',
      position: { x: 0, y: 0 },
      data: nodeData(
        'any-node',
        'v1.0.0',
        nodeConfig('any-node', [handle('in', 'input', ['any'])], [handle('out', 'output', ['any'])])
      ),
    };
    useWorkflowStore.setState({ nodes: [node], edges: [] });

    const { result } = renderHook(() => useWorkflowCanvas());
    const conn: Connection = {
      source: 'self',
      target: 'self',
      sourceHandle: 'out',
      targetHandle: 'in',
    };
    expect(result.current.isValidConnection(conn)).toBe(false);
  });

  /**
   * `maxConnections` on an input handle must be enforced. Once the limit
   * is reached, any further connection MUST be rejected.
   */
  it('rejects a connection when the target input has reached maxConnections', () => {
    const srcA = {
      id: 'a',
      type: 'aiNode',
      position: { x: 0, y: 0 },
      data: nodeData(
        'producer',
        'v1.0.0',
        nodeConfig('producer', [], [handle('out', 'output', ['any'])])
      ),
    };
    const srcB = {
      id: 'b',
      type: 'aiNode',
      position: { x: 0, y: 100 },
      data: nodeData(
        'producer',
        'v1.0.0',
        nodeConfig('producer', [], [handle('out', 'output', ['any'])])
      ),
    };
    const sink = {
      id: 'sink',
      type: 'aiNode',
      position: { x: 300, y: 0 },
      data: nodeData(
        'sink',
        'v1.0.0',
        nodeConfig(
          'sink',
          // Allow only 1 inbound connection on `in`.
          [handle('in', 'input', ['any'], { maxConnections: 1 })],
          []
        )
      ),
    };

    useWorkflowStore.setState({
      nodes: [srcA, srcB, sink],
      edges: [
        {
          id: 'a-out-sink-in',
          source: 'a',
          target: 'sink',
          sourceHandle: 'out',
          targetHandle: 'in',
        },
      ],
    });

    const { result } = renderHook(() => useWorkflowCanvas());
    // A second connection into `sink.in` from `b` must be rejected
    // because `maxConnections = 1` is already reached.
    const conn: Connection = {
      source: 'b',
      target: 'sink',
      sourceHandle: 'out',
      targetHandle: 'in',
    };
    expect(result.current.isValidConnection(conn)).toBe(false);
  });

  /**
   * The wired callback reflects the live store state — after edges or
   * nodes change, the next call uses the new snapshot. This is the
   * promise of the memoized callback that closes over `nodes` + `edges`.
   */
  it('reflects store updates via the memoized callback', () => {
    const producer = {
      id: 'p',
      type: 'aiNode',
      position: { x: 0, y: 0 },
      data: nodeData(
        'producer',
        'v1.0.0',
        nodeConfig('producer', [], [handle('out', 'output', ['any'])])
      ),
    };
    const sink = {
      id: 's',
      type: 'aiNode',
      position: { x: 300, y: 0 },
      data: nodeData(
        'sink',
        'v1.0.0',
        nodeConfig('sink', [handle('in', 'input', ['any'], { maxConnections: 1 })], [])
      ),
    };

    useWorkflowStore.setState({ nodes: [producer, sink], edges: [] });

    const { result, rerender } = renderHook(() => useWorkflowCanvas());
    const conn: Connection = {
      source: 'p',
      target: 's',
      sourceHandle: 'out',
      targetHandle: 'in',
    };
    // Initially valid — no existing edges, maxConnections not reached.
    expect(result.current.isValidConnection(conn)).toBe(true);

    // Add the one allowed inbound edge and force the hook to observe
    // the store update.
    act(() => {
      useWorkflowStore.setState({
        edges: [
          {
            id: 'p-out-s-in',
            source: 'p',
            target: 's',
            sourceHandle: 'out',
            targetHandle: 'in',
          },
        ],
      });
    });
    rerender();

    // Now the same connection must be rejected.
    expect(result.current.isValidConnection(conn)).toBe(false);
  });
});

describe('useWorkflowCanvas — onNodesChange applies every batch of a gesture', () => {
  beforeEach(() => {
    useWorkflowStore.setState({ nodes: [], edges: [], selectedNodeIds: [] });
  });

  /**
   * React Flow emits MORE THAN ONE change batch per pointer gesture: a click
   * with a pixel of drift is a `select` batch and then a `position` batch,
   * both delivered before React re-renders. Applying the second against the
   * `nodes` the render captured undid the first — the node was selected for
   * one tick and then overwritten by a move of zero pixels. That was the
   * "doesn't select on the first click" bug. Changes must be applied to the
   * store's current state, so both batches survive.
   */
  it('keeps the selection when a position batch follows the select batch before a re-render', () => {
    const cfg = nodeConfig('delay', [], []);
    const make = (id: string, x: number) => ({
      id,
      type: 'aiNode',
      position: { x, y: 0 },
      data: nodeData('delay', '1.0.0', cfg),
    });
    useWorkflowStore.setState({ nodes: [make('a', 0), make('b', 200)] as never });
    const { result } = renderHook(() => useWorkflowCanvas());

    act(() => {
      // Same tick, same callback identity: no re-render between the two.
      result.current.onNodesChange([{ id: 'b', type: 'select', selected: true }]);
      result.current.onNodesChange([
        { id: 'b', type: 'position', position: { x: 200, y: 0 }, dragging: false },
      ]);
    });

    const after = useWorkflowStore.getState().nodes as Array<{ id: string; selected?: boolean }>;
    expect(after.find((n) => n.id === 'b')?.selected).toBe(true);
    expect(after.find((n) => n.id === 'a')?.selected).toBeFalsy();
  });

  it('a later select batch deselects the previously selected node', () => {
    const cfg = nodeConfig('delay', [], []);
    useWorkflowStore.setState({
      nodes: [
        {
          id: 'a',
          type: 'aiNode',
          position: { x: 0, y: 0 },
          selected: true,
          data: nodeData('delay', '1.0.0', cfg),
        },
        {
          id: 'b',
          type: 'aiNode',
          position: { x: 200, y: 0 },
          data: nodeData('delay', '1.0.0', cfg),
        },
      ] as never,
    });
    const { result } = renderHook(() => useWorkflowCanvas());
    act(() => {
      result.current.onNodesChange([
        { id: 'a', type: 'select', selected: false },
        { id: 'b', type: 'select', selected: true },
      ]);
    });
    const after = useWorkflowStore.getState().nodes as Array<{ id: string; selected?: boolean }>;
    expect(after.map((n) => [n.id, !!n.selected])).toEqual([
      ['a', false],
      ['b', true],
    ]);
  });
});
