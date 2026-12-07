import { useCallback, useMemo } from 'react';
import type { Connection, NodeChange, EdgeChange, Node, Edge } from '@xyflow/react';
import { applyNodeChanges, applyEdgeChanges } from '@xyflow/react';
import {
  useWorkflowNodes,
  useWorkflowEdges,
  useSelectedNodeIds,
  useWorkflowActions,
  useWorkflowStore,
} from '../store';
import { recordRecentNode } from '../utils/nodeSpec';
import {
  isValidConnection as isValidConnectionImpl,
  type WorkflowNode,
} from '../utils/connectionValidator';

export const useWorkflowCanvas = () => {
  const nodes = useWorkflowNodes();
  const edges = useWorkflowEdges();
  const selectedNodeIds = useSelectedNodeIds();
  const { addNode, removeNodes, setNodes, setNodesInFlight, setEdges, addEdge, setSelectedNodes } =
    useWorkflowActions();

  /**
   * Memoized connection validator bound to the current `nodes` and `edges`.
   *
   * Delegates to the pure `isValidConnection` utility so ReactFlow can gate
   * invalid edges before they reach `onConnect`. Rejects:
   *   - self-connections
   *   - incompatible handle data types (e.g. trigger → json)
   *   - connections that exceed a target input's `maxConnections` limit
   *
   * React Flow v12 passes either a `Connection` (during drag) or an `Edge`
   * (during re-validation of an existing edge) into this callback. Both
   * shapes share the `source`/`target`/`sourceHandle`/`targetHandle` fields
   * the validator uses, so we accept the wider union.
   */
  const isValidConnection = useCallback(
    (edgeOrConnection: Edge | Connection): boolean => {
      const connection: Connection = {
        source: edgeOrConnection.source,
        target: edgeOrConnection.target,
        sourceHandle: edgeOrConnection.sourceHandle ?? null,
        targetHandle: edgeOrConnection.targetHandle ?? null,
      };
      return isValidConnectionImpl(connection, nodes as unknown as WorkflowNode[], edges);
    },
    [nodes, edges]
  );

  // Changes are applied to the store's CURRENT nodes, never to the `nodes` this
  // render captured. React Flow emits more than one change batch per gesture —
  // a click with a pixel of pointer drift is a `select` batch followed by a
  // `position` batch before React re-renders — and applying the second batch
  // to the pre-selection snapshot silently undid the first. That was the
  // "doesn't select on the first click" report: the node WAS selected for one
  // tick, then overwritten by a move of zero pixels.
  //
  // Undo points: React Flow routes the Delete key and the node's trash button
  // through this stream as `remove` changes (and drops as `add`), so those are
  // checkpointed here. `select`, `dimensions` and in-flight `position` batches
  // are not — a drag checkpoints once, at drag start (see onNodeDragStart).
  const onNodesChange = useCallback(
    (changes: NodeChange[]) => {
      const store = useWorkflowStore.getState();
      if (changes.some((c) => c.type === 'remove' || c.type === 'add')) {
        store.actions.checkpoint();
      }
      const current = useWorkflowStore.getState().nodes;
      const next = applyNodeChanges(changes, current as Node[]) as typeof current;
      // A pointer frame mid-drag only moves positions: store it without
      // re-serializing the graph for `isDirty`. React Flow sends the final
      // position of a drag with `dragging: false`, and that frame commits.
      const inFlight =
        changes.length > 0 && changes.every((c) => c.type === 'position' && c.dragging === true);
      if (inFlight) setNodesInFlight(next);
      else setNodes(next);
      // React Flow removes the edges IT can see alongside a deleted node. A
      // collapsed block draws none of its internal edges, so deleting its members
      // would otherwise strand those edges in the store — and a saved pipeline
      // with an edge to a missing node fails validation. Prune by endpoint.
      if (changes.some((c) => c.type === 'remove')) {
        const alive = new Set(next.map((n) => n.id));
        const edges = useWorkflowStore.getState().edges;
        const kept = edges.filter((e) => alive.has(e.source) && alive.has(e.target));
        if (kept.length !== edges.length) setEdges(kept);
      }
    },
    [setNodes, setNodesInFlight, setEdges]
  );

  const onEdgesChange = useCallback(
    (changes: EdgeChange[]) => {
      const store = useWorkflowStore.getState();
      if (changes.some((c) => c.type === 'remove' || c.type === 'add')) {
        store.actions.checkpoint();
      }
      setEdges(applyEdgeChanges(changes, useWorkflowStore.getState().edges));
    },
    [setEdges]
  );

  /** A drag is one undo step: checkpoint the pre-drag positions once. */
  const onNodeDragStart = useCallback(() => {
    useWorkflowStore.getState().actions.checkpoint();
  }, []);

  const onConnect = useCallback(
    (connection: Connection) => {
      if (connection.source && connection.target) {
        const newEdge: Edge = {
          id: `${connection.source}-${connection.sourceHandle}-${connection.target}-${connection.targetHandle}`,
          source: connection.source,
          target: connection.target,
          sourceHandle: connection.sourceHandle,
          targetHandle: connection.targetHandle,
        };
        addEdge(newEdge);
      }
    },
    [addEdge]
  );

  const onDrop = useCallback(
    (
      event: React.DragEvent,
      reactFlowInstance: {
        screenToFlowPosition: (pos: { x: number; y: number }) => { x: number; y: number };
      }
    ) => {
      event.preventDefault();

      const payload = event.dataTransfer.getData('application/reactflow');
      if (!payload) return;

      let spec: { nodeId: string; version: string; title: string; category: string };
      try {
        spec = JSON.parse(payload);
      } catch {
        return;
      }

      if (!spec?.nodeId || !spec?.version) return;

      const position = reactFlowInstance.screenToFlowPosition({
        x: event.clientX,
        y: event.clientY,
      });

      addNode(spec, position);
      recordRecentNode(spec.nodeId);
    },
    [addNode]
  );

  const onDragOver = useCallback((event: React.DragEvent) => {
    event.preventDefault();
    event.dataTransfer.dropEffect = 'move';
  }, []);

  const onSelectionChange = useCallback(
    ({ nodes: selectedNodes }: { nodes: Node[] }) => {
      setSelectedNodes(selectedNodes.map((n) => n.id));
    },
    [setSelectedNodes]
  );

  const deleteSelectedNodes = useCallback(() => {
    if (selectedNodeIds.length > 0) {
      removeNodes(selectedNodeIds);
    }
  }, [selectedNodeIds, removeNodes]);

  return useMemo(
    () => ({
      nodes,
      edges,
      selectedNodeIds,
      onNodesChange,
      onNodeDragStart,
      onEdgesChange,
      onConnect,
      onDrop,
      onDragOver,
      onSelectionChange,
      deleteSelectedNodes,
      isValidConnection,
    }),
    [
      nodes,
      edges,
      selectedNodeIds,
      onNodesChange,
      onNodeDragStart,
      onEdgesChange,
      onConnect,
      onDrop,
      onDragOver,
      onSelectionChange,
      deleteSelectedNodes,
      isValidConnection,
    ]
  );
};
