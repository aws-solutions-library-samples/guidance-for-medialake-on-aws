/**
 * useBlockView — the block layer between the store and React Flow.
 *
 * Owns the one piece of state blocks add to the canvas: which block instances
 * are collapsed. The DEFAULT follows the canvas density — `compact` collapses
 * every block, `comfortable` expands every block — so the density toggle is
 * also the "collapse all my blocks" control, as asked. A per-block toggle then
 * INVERTS the default for that block, and flipping density clears the
 * overrides, so the toggle doubles as a reset.
 *
 * Also translates what React Flow reports about derived nodes back into store
 * terms: a drag of a collapsed proxy moves every member by the same delta; a
 * connection made on a proxy handle is recorded on the member it belongs to;
 * change events for derived nodes never reach the store, because the store
 * has never heard of them.
 */

import { useCallback, useEffect, useMemo, useState } from 'react';

const EMPTY: ReadonlySet<string> = new Set();
import type { Connection, Edge, Node, NodeChange } from '@xyflow/react';
import { subscribeCanvasDensity, useCanvasDensity } from '../store/canvasPreferencesStore';
import { useWorkflowStore } from '../store';
import { useBlocks } from '../api/blockHooks';
import {
  BLOCK_GROUP_TYPE,
  blockInstanceOfProxy,
  buildBlockView,
  deriveBlockGroups,
  isDerivedNodeId,
  isProxyEdgeId,
  isProxyNodeId,
  resolveProxyConnection,
  type GroupableNode,
} from '../utils/blockGrouping';

export interface BlockView {
  nodes: Node[];
  edges: Edge[];
  /** True when at least one block instance is on the canvas. */
  hasBlocks: boolean;
  /** Filter and translate node changes before they reach the store. */
  translateNodeChanges: (changes: NodeChange[]) => NodeChange[];
  /** Resolve a connection made on a proxy to its member. */
  translateConnection: (c: Connection) => Connection;
  /** The store edge an edge in the view stands for (proxy edges are renamed). */
  realEdgeId: (viewEdgeId: string) => string;
  toggle: (blockInstanceId: string) => void;
}

export interface BlockViewActions {
  onDelete?: (blockInstanceId: string) => void;
  onUngroup?: (blockInstanceId: string) => void;
}

export function useBlockView(
  nodes: readonly Node[],
  edges: readonly Edge[],
  actions: BlockViewActions = {}
): BlockView {
  const density = useCanvasDensity();
  const compact = density === 'compact';
  const { data: blocks } = useBlocks();

  // Per-block inversions of the density default. Cleared whenever density
  // changes, so the density toggle doubles as "reset every block to the default".
  // A store subscription rather than an effect on `density`: the reset happens in
  // the store's notification, not as a synchronous setState inside an effect body.
  const [inverted, setInverted] = useState<ReadonlySet<string>>(EMPTY);
  useEffect(() => subscribeCanvasDensity(() => setInverted(EMPTY)), []);

  // Measured sizes of the DERIVED nodes. React Flow v12 renders a node
  // `visibility: hidden` until it has dimensions, and in controlled mode it is
  // the app that has to keep them: normally `applyNodeChanges` writes
  // `measured` onto the store node, but derived nodes are rebuilt from the store
  // on every render and would lose it — so the group box and the proxy were in
  // the DOM and invisible. Kept here and re-attached each build.
  const [measured, setMeasured] = useState<Map<string, { width: number; height: number }>>(
    () => new Map()
  );

  const groups = useMemo(() => deriveBlockGroups(nodes as unknown as GroupableNode[]), [nodes]);

  const collapsed = useMemo(() => {
    const set = new Set<string>();
    for (const g of groups) {
      const isCollapsed = compact !== inverted.has(g.blockInstanceId);
      if (isCollapsed) set.add(g.blockInstanceId);
    }
    return set;
  }, [groups, compact, inverted]);

  const toggle = useCallback((blockInstanceId: string) => {
    setInverted((prev) => {
      const next = new Set(prev);
      if (next.has(blockInstanceId)) next.delete(blockInstanceId);
      else next.add(blockInstanceId);
      return next;
    });
  }, []);

  const nameFor = useCallback(
    (sourceBlockId: string | undefined) =>
      blocks?.find((b) => b.blockId === sourceBlockId)?.name ?? sourceBlockId ?? '',
    [blocks]
  );

  const view = useMemo(() => {
    const built = buildBlockView(nodes as unknown as (GroupableNode & Node)[], edges, {
      collapsed,
      nameFor,
      onToggle: toggle,
      onDelete: actions.onDelete,
      onUngroup: actions.onUngroup,
    });
    return {
      ...built,
      nodes: built.nodes.map((n) => {
        if (!isDerivedNodeId(n.id)) return n;
        const m = measured.get(n.id);
        // A group box knows its own size; a proxy is measured after first paint.
        const own =
          n.type === BLOCK_GROUP_TYPE
            ? { width: n.data.width as number, height: n.data.height as number }
            : undefined;
        const dims = m ?? own;
        return dims ? { ...n, measured: dims, width: dims.width, height: dims.height } : n;
      }),
    };
  }, [nodes, edges, collapsed, nameFor, toggle, measured, actions.onDelete, actions.onUngroup]);

  // Member ids by proxy, for proxy drags. Rebuilt from the same groups.
  const membersOfProxy = useMemo(() => {
    const m = new Map<string, string[]>();
    for (const g of groups) m.set(g.blockInstanceId, g.memberIds);
    return m;
  }, [groups]);

  const translateNodeChanges = useCallback(
    (changes: NodeChange[]): NodeChange[] => {
      const out: NodeChange[] = [];
      for (const c of changes) {
        const id = 'id' in c ? c.id : undefined;
        if (!id || !isDerivedNodeId(id)) {
          out.push(c);
          continue;
        }
        // A proxy drag: move the members by the proxy's delta. React Flow
        // reports the proxy's NEW position; the delta is against where the view
        // placed it, which is the members' top-left.
        if (c.type === 'position' && isProxyNodeId(id) && c.position) {
          const instance = blockInstanceOfProxy(id);
          const members = membersOfProxy.get(instance) ?? [];
          const proxy = view.nodes.find((n) => n.id === id);
          if (!proxy) continue;
          const dx = c.position.x - proxy.position.x;
          const dy = c.position.y - proxy.position.y;
          if (dx === 0 && dy === 0) continue;
          const store = useWorkflowStore.getState().nodes;
          for (const mid of members) {
            const m = store.find((n) => n.id === mid);
            if (!m) continue;
            out.push({
              type: 'position',
              id: mid,
              position: { x: m.position.x + dx, y: m.position.y + dy },
              dragging: c.dragging,
            });
          }
          continue;
        }
        // Selection on a proxy selects its members, so keyboard commands
        // (delete, duplicate, copy) act on the block as a whole.
        if (c.type === 'select' && isProxyNodeId(id)) {
          const members = membersOfProxy.get(blockInstanceOfProxy(id)) ?? [];
          for (const mid of members) out.push({ type: 'select', id: mid, selected: c.selected });
          continue;
        }
        // A derived node's measurement is kept HERE, not in the store.
        if (c.type === 'dimensions' && c.dimensions) {
          const { width, height } = c.dimensions;
          setMeasured((prev) => {
            const cur = prev.get(id);
            if (cur && cur.width === width && cur.height === height) return prev;
            const next = new Map(prev);
            next.set(id, { width, height });
            return next;
          });
          continue;
        }
        // Anything else about a derived node (remove, replace) is dropped.
      }
      return out;
    },
    [membersOfProxy, view.nodes]
  );

  const translateConnection = useCallback((c: Connection) => resolveProxyConnection(c), []);

  const realEdgeId = useCallback(
    (viewEdgeId: string) => {
      if (!isProxyEdgeId(viewEdgeId)) return viewEdgeId;
      const e = view.edges.find((x) => x.id === viewEdgeId);
      return (e?.data?.realEdgeId as string | undefined) ?? viewEdgeId;
    },
    [view.edges]
  );

  return {
    nodes: view.nodes,
    edges: view.edges,
    hasBlocks: groups.length > 0,
    translateNodeChanges,
    translateConnection,
    realEdgeId,
    toggle,
  };
}
