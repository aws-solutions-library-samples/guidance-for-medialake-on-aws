/**
 * Block grouping — a VIEW over the store, never a change to it.
 *
 * Members placed by a block carry one shared `blockInstanceId`. From that, and
 * nothing else, this module derives what the canvas draws:
 *
 *   expanded   a decorative group box around the members, named for the block,
 *              with a collapse control — the authoring-time sibling of the wave
 *              box the replay canvas draws around a runtime Parallel
 *   collapsed  the members hidden, one proxy node in their place whose handles
 *              are the block's Needs (unconnected member inputs) and Gives
 *              (unconnected member outputs), and every edge that crossed the
 *              block boundary re-anchored to the proxy
 *
 * The store's nodes and edges are untouched in both states. Serialization,
 * undo, deploy and the Step Function see exactly the graph the user built; only
 * the picture changes. That is why a proxy edge's id is prefixed and its
 * handles encode `<memberId>::<handle>` — so a connection made ON the proxy can
 * be translated back to the member it really lands on.
 *
 * A group needs at least two members present. Delete all but one and the block
 * is simply a node again; there is nothing left to group.
 */

import type { Edge, Node } from '@xyflow/react';

export const BLOCK_GROUP_TYPE = 'blockGroup';
/**
 * The label bar of an EXPANDED block, as its own node above everything else.
 *
 * The group box has to sit behind its members (zIndex -1). Its controls used to
 * be drawn inside it, so a node from another block dropped on top covered them
 * and the block could no longer be collapsed, set, ungrouped or deleted — found
 * live. The bar is now a separate derived node at the top of the stack.
 */
export const BLOCK_LABEL_TYPE = 'blockLabel';
export const BLOCK_PROXY_TYPE = 'blockProxy';
const GROUP_ID_PREFIX = 'blockgroup:';
const LABEL_ID_PREFIX = 'blocklabel:';
const PROXY_ID_PREFIX = 'blockproxy:';
const PROXY_EDGE_PREFIX = 'blockproxy-edge:';
const HANDLE_SEP = '::';

/** Padding around the members inside the group box, in flow px. */
const PAD = 16;
/** Room for the label pill above the members. */
const HEADER = 22;
/** Fallbacks when React Flow has not measured a node yet. */
const FALLBACK_W = 260;
const FALLBACK_H = 120;

export interface MemberHandle {
  id: string;
  label?: string;
  dataTypes?: string[];
  kinds?: string[];
}

/** The slice of a canvas node this module reads. */
export interface GroupableNode {
  id: string;
  position: { x: number; y: number };
  measured?: { width?: number; height?: number };
  width?: number;
  height?: number;
  hidden?: boolean;
  data: {
    label: string;
    blockInstanceId?: string;
    sourceBlockId?: string;
    config?: { inputs?: MemberHandle[]; outputs?: MemberHandle[] };
  };
}

export interface BlockGroup {
  blockInstanceId: string;
  sourceBlockId: string | undefined;
  memberIds: string[];
  box: { x: number; y: number; width: number; height: number };
}

export interface ProxyPort {
  /** `<memberId>::<handle>` — the id the proxy's Handle renders with. */
  id: string;
  memberId: string;
  handle: string;
  label: string;
  kinds: string[];
}

export function proxyHandleId(memberId: string, handle: string): string {
  return `${memberId}${HANDLE_SEP}${handle}`;
}

/** Inverse of `proxyHandleId`. Null when the id is not a proxy handle. */
export function parseProxyHandle(
  id: string | null | undefined
): { memberId: string; handle: string } | null {
  if (!id) return null;
  const i = id.indexOf(HANDLE_SEP);
  if (i <= 0) return null;
  return { memberId: id.slice(0, i), handle: id.slice(i + HANDLE_SEP.length) };
}

export function isProxyNodeId(id: string): boolean {
  return id.startsWith(PROXY_ID_PREFIX);
}
export function isGroupNodeId(id: string): boolean {
  return id.startsWith(GROUP_ID_PREFIX);
}
export function isDerivedNodeId(id: string): boolean {
  return isProxyNodeId(id) || isGroupNodeId(id) || id.startsWith(LABEL_ID_PREFIX);
}
export function isProxyEdgeId(id: string): boolean {
  return id.startsWith(PROXY_EDGE_PREFIX);
}
export function proxyNodeId(blockInstanceId: string): string {
  return `${PROXY_ID_PREFIX}${blockInstanceId}`;
}
export function blockInstanceOfProxy(proxyId: string): string {
  return proxyId.slice(PROXY_ID_PREFIX.length);
}

function size(n: GroupableNode): { w: number; h: number } {
  return {
    w: n.measured?.width ?? n.width ?? FALLBACK_W,
    h: n.measured?.height ?? n.height ?? FALLBACK_H,
  };
}

/** Members grouped by block instance, with each group's bounding box. */
export function deriveBlockGroups(nodes: readonly GroupableNode[]): BlockGroup[] {
  const byInstance = new Map<string, GroupableNode[]>();
  for (const n of nodes) {
    const id = n.data.blockInstanceId;
    if (!id) continue;
    const list = byInstance.get(id);
    if (list) list.push(n);
    else byInstance.set(id, [n]);
  }
  const groups: BlockGroup[] = [];
  for (const [blockInstanceId, members] of byInstance) {
    if (members.length < 2) continue;
    let minX = Infinity;
    let minY = Infinity;
    let maxX = -Infinity;
    let maxY = -Infinity;
    for (const m of members) {
      const { w, h } = size(m);
      minX = Math.min(minX, m.position.x);
      minY = Math.min(minY, m.position.y);
      maxX = Math.max(maxX, m.position.x + w);
      maxY = Math.max(maxY, m.position.y + h);
    }
    groups.push({
      blockInstanceId,
      sourceBlockId: members[0].data.sourceBlockId,
      memberIds: members.map((m) => m.id),
      box: {
        x: minX - PAD,
        y: minY - PAD - HEADER,
        width: maxX - minX + PAD * 2,
        height: maxY - minY + PAD * 2 + HEADER,
      },
    });
  }
  return groups;
}

/**
 * The block's ports when read as one unit: member inputs with no edge from
 * another member, and member outputs with no edge to another member. Triggers
 * are never a Need and error outputs never a Give — the same rule the backend's
 * `derive_ports` applies.
 */
export function deriveProxyPorts(
  members: readonly GroupableNode[],
  edges: readonly Edge[]
): { inputs: ProxyPort[]; outputs: ProxyPort[] } {
  const ids = new Set(members.map((m) => m.id));
  const fedInternally = new Set<string>();
  const drainedInternally = new Set<string>();
  for (const e of edges) {
    if (ids.has(e.source) && ids.has(e.target)) {
      fedInternally.add(proxyHandleId(e.target, e.targetHandle ?? 'input'));
      drainedInternally.add(proxyHandleId(e.source, e.sourceHandle ?? 'output'));
    }
  }
  const inputs: ProxyPort[] = [];
  const outputs: ProxyPort[] = [];
  for (const m of members) {
    for (const h of m.data.config?.inputs ?? []) {
      const kinds = h.kinds ?? h.dataTypes ?? [];
      if (kinds.includes('trigger')) continue;
      const id = proxyHandleId(m.id, h.id);
      if (!fedInternally.has(id)) {
        inputs.push({ id, memberId: m.id, handle: h.id, label: h.label ?? h.id, kinds });
      }
    }
    for (const h of m.data.config?.outputs ?? []) {
      const kinds = h.kinds ?? h.dataTypes ?? [];
      if (kinds.includes('error')) continue;
      const id = proxyHandleId(m.id, h.id);
      if (!drainedInternally.has(id)) {
        outputs.push({ id, memberId: m.id, handle: h.id, label: h.label ?? h.id, kinds });
      }
    }
  }
  return { inputs, outputs };
}

export interface BlockViewOptions {
  /** Block instance ids currently collapsed. */
  collapsed: ReadonlySet<string>;
  /** Display name for a block, by its catalog id. Falls back to the id. */
  nameFor: (sourceBlockId: string | undefined) => string;
  onToggle: (blockInstanceId: string) => void;
  /** Delete every member of the block. Omitted → no delete control. */
  onDelete?: (blockInstanceId: string) => void;
  /** Keep the members, drop the grouping. Omitted → no ungroup control. */
  onUngroup?: (blockInstanceId: string) => void;
}

/**
 * The nodes and edges to RENDER, given the store's nodes and edges.
 *
 * Expanded groups gain a `blockGroup` node behind their members; collapsed
 * groups hide their members and gain a `blockProxy` node plus re-anchored
 * boundary edges. Internal edges of a collapsed group are dropped from the
 * picture (both ends are hidden).
 */
export function buildBlockView<N extends GroupableNode & Node>(
  nodes: readonly N[],
  edges: readonly Edge[],
  opts: BlockViewOptions
): { nodes: Node[]; edges: Edge[] } {
  const groups = deriveBlockGroups(nodes);
  if (groups.length === 0) return { nodes: [...nodes], edges: [...edges] };

  const byId = new Map(nodes.map((n) => [n.id, n]));
  const hidden = new Set<string>();
  const memberToProxy = new Map<string, string>();
  const derived: Node[] = [];

  for (const g of groups) {
    const name = opts.nameFor(g.sourceBlockId);
    if (opts.collapsed.has(g.blockInstanceId)) {
      const members = g.memberIds.map((id) => byId.get(id)!).filter(Boolean);
      const ports = deriveProxyPorts(members, edges);
      const pid = proxyNodeId(g.blockInstanceId);
      for (const id of g.memberIds) {
        hidden.add(id);
        memberToProxy.set(id, pid);
      }
      derived.push({
        id: pid,
        type: BLOCK_PROXY_TYPE,
        position: { x: g.box.x + PAD, y: g.box.y + PAD + HEADER },
        draggable: true,
        selectable: true,
        deletable: false,
        data: {
          blockInstanceId: g.blockInstanceId,
          sourceBlockId: g.sourceBlockId,
          name,
          memberCount: g.memberIds.length,
          inputs: ports.inputs,
          outputs: ports.outputs,
          onToggle: opts.onToggle,
          onDelete: opts.onDelete,
          onUngroup: opts.onUngroup,
        },
      });
    } else {
      derived.push({
        id: `${GROUP_ID_PREFIX}${g.blockInstanceId}`,
        type: BLOCK_GROUP_TYPE,
        position: { x: g.box.x, y: g.box.y },
        draggable: false,
        selectable: false,
        deletable: false,
        zIndex: -1,
        data: {
          blockInstanceId: g.blockInstanceId,
          sourceBlockId: g.sourceBlockId,
          name,
          memberCount: g.memberIds.length,
          width: g.box.width,
          height: g.box.height,
          onToggle: opts.onToggle,
          onDelete: opts.onDelete,
          onUngroup: opts.onUngroup,
        },
      });
      derived.push({
        id: `${LABEL_ID_PREFIX}${g.blockInstanceId}`,
        type: BLOCK_LABEL_TYPE,
        // Centred over the box's top edge, like the pill used to be.
        position: { x: g.box.x, y: g.box.y - 12 },
        draggable: false,
        selectable: false,
        deletable: false,
        zIndex: 1000,
        data: {
          blockInstanceId: g.blockInstanceId,
          sourceBlockId: g.sourceBlockId,
          name,
          memberCount: g.memberIds.length,
          width: g.box.width,
          onToggle: opts.onToggle,
          onDelete: opts.onDelete,
          onUngroup: opts.onUngroup,
        },
      });
    }
  }

  const outNodes: Node[] = [
    ...derived.filter((d) => d.type === BLOCK_GROUP_TYPE),
    ...nodes.map((n) => (hidden.has(n.id) ? ({ ...n, hidden: true } as Node) : (n as Node))),
    ...derived.filter((d) => d.type === BLOCK_PROXY_TYPE || d.type === BLOCK_LABEL_TYPE),
  ];

  if (hidden.size === 0) return { nodes: outNodes, edges: [...edges] };

  const outEdges: Edge[] = [];
  for (const e of edges) {
    const srcHidden = hidden.has(e.source);
    const tgtHidden = hidden.has(e.target);
    if (srcHidden && tgtHidden) continue; // internal to a collapsed block
    if (!srcHidden && !tgtHidden) {
      outEdges.push(e);
      continue;
    }
    outEdges.push({
      ...e,
      id: `${PROXY_EDGE_PREFIX}${e.id}`,
      source: srcHidden ? memberToProxy.get(e.source)! : e.source,
      sourceHandle: srcHidden
        ? proxyHandleId(e.source, e.sourceHandle ?? 'output')
        : e.sourceHandle,
      target: tgtHidden ? memberToProxy.get(e.target)! : e.target,
      targetHandle: tgtHidden ? proxyHandleId(e.target, e.targetHandle ?? 'input') : e.targetHandle,
      // A boundary edge is real and deletable; the proxy id is only how it is drawn.
      data: { ...(e.data ?? {}), realEdgeId: e.id },
    });
  }
  return { nodes: outNodes, edges: outEdges };
}

/**
 * Translate a connection made on a proxy back to the member it lands on. A
 * connection with no proxy end is returned unchanged.
 */
export function resolveProxyConnection<
  T extends {
    source: string;
    sourceHandle?: string | null;
    target: string;
    targetHandle?: string | null;
  },
>(c: T): T {
  let out = { ...c };
  if (isProxyNodeId(c.source)) {
    const p = parseProxyHandle(c.sourceHandle);
    if (p) out = { ...out, source: p.memberId, sourceHandle: p.handle };
  }
  if (isProxyNodeId(c.target)) {
    const p = parseProxyHandle(c.targetHandle);
    if (p) out = { ...out, target: p.memberId, targetHandle: p.handle };
  }
  return out;
}
