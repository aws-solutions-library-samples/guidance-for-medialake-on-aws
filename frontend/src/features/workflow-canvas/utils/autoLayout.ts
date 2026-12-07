/**
 * autoLayout — shared, framework-light graph layout for the workflow canvas.
 *
 * One layout core, three consumers:
 *   1. Editor  — a manual "Auto-organize" action reflows the authored graph and
 *      marks it dirty so the next Save persists the tidied positions.
 *   2. Replay  — the read-only execution canvas reflows automatically ONLY when
 *      the as-ran snapshot has degenerate or overlapping positions (e.g. a
 *      programmatically launched / migrated pipeline whose nodes all sit at the
 *      serializer's `(0,0)` fallback), so playback never shows a pile of nodes.
 *   3. Future  — any canvas surface that needs a clean DAG layout.
 *
 * Layout is delegated to Dagre (the layered/hierarchical engine React Flow's
 * own docs use). We keep this module free of React and the store so it stays
 * unit-testable like `canvasExecutionModel`.
 *
 * Coordinate note: Dagre positions a node by its CENTER; React Flow anchors a
 * node by its TOP-LEFT. Every position we emit is therefore shifted by half the
 * node's size — the standard React Flow ⇄ Dagre reconciliation.
 */

import Dagre from '@dagrejs/dagre';
import { Position, type Node, type Edge } from '@xyflow/react';

import { WAVE_NODE_HEIGHT } from './canvasExecutionModel';

/** Flow direction. Mirrors Dagre's `rankdir`. */
export type LayoutDirection = 'LR' | 'TB' | 'RL' | 'BT';

/** Dagre ranking algorithm — controls how ranks (columns/rows) are assigned. */
export type LayoutRanker = 'network-simplex' | 'tight-tree' | 'longest-path';

export interface LayoutOptions {
  /**
   * Flow direction. `'LR'` (default) matches the authored canvas, whose AINode
   * puts the target handle on the left and the source on the right. `'TB'`
   * lays the graph out top-to-bottom.
   */
  direction?: LayoutDirection;
  /**
   * Gap (px) between sibling nodes in the SAME rank. For `LR` this is the
   * vertical gap between stacked nodes; for `TB` the horizontal gap.
   */
  nodeSep?: number;
  /**
   * Gap (px) between ranks (the columns in `LR`, the rows in `TB`). The number
   * of ranks is derived from the graph's dependency depth, not configured.
   */
  rankSep?: number;
  /** Spacing (px) reserved between parallel edges. */
  edgeSep?: number;
  /** Outer margin (px) around the whole graph. */
  margin?: number;
  /** Ranking algorithm. Defaults to the compact, balanced `network-simplex`. */
  ranker?: LayoutRanker;
  /**
   * Per-node fallback size when a node carries no measured/explicit size.
   * Defaults to the wave-box node footprint so layout and the replay wave
   * containers agree on how much room a node takes.
   */
  defaultNodeWidth?: number;
  defaultNodeHeight?: number;
}

/** Overlap-detection tuning. */
export interface OverlapOptions {
  defaultNodeWidth?: number;
  defaultNodeHeight?: number;
  /**
   * Allowed overlap (px) before two nodes count as colliding. A small positive
   * value tolerates snap-grid touching / shared borders so a tidy authored
   * layout is not falsely flagged.
   */
  tolerance?: number;
}

/**
 * Fallback node footprint when a node carries no measured size (e.g. replay
 * hydration, before React Flow has measured). Matches AINode's max width so
 * spacing and overlap detection assume the widest a node can be rather than
 * the wave-box estimate, which was sized for the older 220px cap.
 */
export const FALLBACK_NODE_WIDTH = 300;

const DEFAULTS = {
  direction: 'LR' as LayoutDirection,
  nodeSep: 60,
  rankSep: 120,
  edgeSep: 20,
  margin: 40,
  ranker: 'network-simplex' as LayoutRanker,
  defaultNodeWidth: FALLBACK_NODE_WIDTH,
  defaultNodeHeight: WAVE_NODE_HEIGHT,
};

/**
 * The options behind the editor's "Auto-layout" button. Replay uses the same
 * ones, so a recorded run is drawn exactly as the user would tidy the pipeline
 * themselves — one layout, not two that drift.
 */
export const EDITOR_LAYOUT_OPTIONS: LayoutOptions = { direction: 'LR' };

/** Node types that participate in layout. Decorative nodes are passed through. */
const LAYOUTABLE_TYPES = new Set(['aiNode']);

/**
 * Vertical gap (px) left between a `map-items` node and the processor node it
 * runs per chunk, when the processor is parked directly beneath it. Small so
 * the pair reads as one unit, but non-zero so their boxes never touch.
 */
const MAP_PROCESSOR_GAP = 40;

/**
 * The processor instance id a `map-items` node runs per chunk, read from either
 * key style. The stored pipeline comes back `snake_case`; the execution
 * snapshot comes back camelCase — same field, two spellings (see
 * graphConnectivity for the full rationale). This module reads both so the
 * below-placement pass works on the editor graph and the replay graph alike.
 */
function mapProcessorTargetId(node: Node): string | undefined {
  const data = node.data as
    | {
        nodeType?: string;
        configuration?: {
          processor?: { node_instance_id?: string; nodeInstanceId?: string };
        };
      }
    | undefined;
  if (data?.nodeType !== 'map-items') return undefined;
  const processor = data.configuration?.processor;
  return processor?.node_instance_id ?? processor?.nodeInstanceId;
}

/**
 * Map of processor-node id → its owning `map-items` node id.
 *
 * A processor node is edgeless in the authored graph BY DESIGN — the compiled
 * Map chain feeds it one chunk per iteration, so it carries no real edge (see
 * graphConnectivity). If we hand that edgeless node to Dagre it ranks it at the
 * root (rank 0 / far left), which is the reported bug: the per-chunk node flies
 * back to the first column instead of sitting under its map node. We therefore
 * pull processors OUT of the Dagre graph and park them beneath their owner
 * afterwards.
 */
function mapProcessorOwners(nodes: Node[]): Map<string, string> {
  const ids = new Set(nodes.map((n) => n.id));
  const owners = new Map<string, string>();
  for (const node of nodes) {
    const target = mapProcessorTargetId(node);
    // A dangling reference owns nothing; and a node can only be parked under one
    // owner — first writer wins, deterministically (node order is stable).
    if (target && ids.has(target) && !owners.has(target)) {
      owners.set(target, node.id);
    }
  }
  return owners;
}

/** A node is decorative (wave container etc.) — kept, but not laid out. */
function isLayoutable(node: Node): boolean {
  // A node with an explicit non-layoutable type (e.g. `waveGroup`) is skipped;
  // undefined type defaults to the authored node type.
  return node.type == null || LAYOUTABLE_TYPES.has(node.type);
}

/** Best-known width/height for a node: measured → explicit → fallback. */
function nodeSize(
  node: Node,
  fallbackW: number,
  fallbackH: number
): { width: number; height: number } {
  const measured = node.measured;
  const width =
    measured?.width ??
    (typeof node.width === 'number' ? node.width : undefined) ??
    (typeof node.style?.width === 'number' ? (node.style.width as number) : undefined) ??
    fallbackW;
  const height =
    measured?.height ??
    (typeof node.height === 'number' ? node.height : undefined) ??
    (typeof node.style?.height === 'number' ? (node.style.height as number) : undefined) ??
    fallbackH;
  return { width, height };
}

/** Handle sides for a given flow direction (so edges leave the right side). */
function handlePositions(direction: LayoutDirection): {
  source: Position;
  target: Position;
} {
  switch (direction) {
    case 'TB':
      return { source: Position.Bottom, target: Position.Top };
    case 'BT':
      return { source: Position.Top, target: Position.Bottom };
    case 'RL':
      return { source: Position.Left, target: Position.Right };
    case 'LR':
    default:
      return { source: Position.Right, target: Position.Left };
  }
}

/**
 * Lay out the graph with Dagre and return nodes with fresh positions.
 *
 * Decorative (non-layoutable) nodes are returned untouched. Edges are returned
 * unchanged. Cycles are handled (`acyclicer: 'greedy'`) so this never throws on
 * a graph with a loop; disconnected nodes are still placed (Dagre ranks them at
 * the root). An empty graph is a no-op.
 */
export function getLayoutedElements(
  nodes: Node[],
  edges: Edge[],
  options: LayoutOptions = {}
): { nodes: Node[]; edges: Edge[] } {
  const opts = { ...DEFAULTS, ...options };
  if (nodes.length === 0) return { nodes, edges };

  const g = new Dagre.graphlib.Graph();
  g.setDefaultEdgeLabel(() => ({}));
  g.setGraph({
    rankdir: opts.direction,
    nodesep: opts.nodeSep,
    ranksep: opts.rankSep,
    edgesep: opts.edgeSep,
    marginx: opts.margin,
    marginy: opts.margin,
    ranker: opts.ranker,
    acyclicer: 'greedy',
  });

  const layoutable = nodes.filter(isLayoutable);

  // Map processors are parked beneath their owner AFTER Dagre runs (see
  // mapProcessorOwners). Ranking them here would either drop them at the root
  // (edgeless → rank 0, the reported bug) or, via the derived link, stretch a
  // phantom rank across the whole graph. So they take no part in ranking.
  const processorOwners = mapProcessorOwners(layoutable);
  const rankedNodes = layoutable.filter((n) => !processorOwners.has(n.id));
  const rankedIds = new Set(rankedNodes.map((n) => n.id));

  for (const node of rankedNodes) {
    const { width, height } = nodeSize(node, opts.defaultNodeWidth, opts.defaultNodeHeight);
    g.setNode(node.id, { width, height });
  }
  for (const edge of edges) {
    // Only wire edges between nodes Dagre ranks; derived/decorative links and
    // any edge touching a parked processor would otherwise create phantom ranks
    // (or pull the processor into the flow instead of beneath its owner).
    if (rankedIds.has(edge.source) && rankedIds.has(edge.target)) {
      g.setEdge(edge.source, edge.target);
    }
  }

  Dagre.layout(g);

  const { source: sourcePosition, target: targetPosition } = handlePositions(opts.direction);

  // Dagre center positions (before top-left conversion). Used by the
  // anti-crossing pass, which reasons about node centers along the cross axis.
  const center = new Map<string, { x: number; y: number }>();
  for (const node of rankedNodes) {
    const pos = g.node(node.id);
    if (pos) center.set(node.id, { x: pos.x, y: pos.y });
  }

  // --- Handle-order-aware anti-crossing pass -------------------------------
  // Dagre minimizes edge crossings between node BODIES but is blind to which
  // OUTPUT HANDLE an edge leaves from. A node with several stacked outputs
  // (e.g. WebVTT Track above Poster Frame above Failure) therefore often has
  // its top handle wired to the lower target and vice-versa, so the edges
  // cross. We fix this deterministically: within each rank, reorder the nodes
  // along the cross axis so a target fed by a higher source handle sits higher.
  // Scales to any number of outputs — the key is the (source-center, handle
  // index) of each node's primary inbound edge.
  reorderRanksByHandleOrder(rankedNodes, edges, center, opts.direction);

  // --- Linear-tail straightening pass --------------------------------------
  // The sweep above only PERMUTES each rank's existing slots, so a sole child
  // whose parent sits on a row the child's rank never occupied is left one row
  // off, sloping its edge for no reason. Snap such 1:1 tails onto their
  // parent's cross-axis line so a source and its only destination render
  // straight/parallel — but only when the target row is clear and the rank
  // order is preserved, so no crossing the sweep fixed is reintroduced.
  straightenLinearTails(
    rankedNodes,
    edges,
    center,
    opts.direction,
    opts.defaultNodeWidth,
    opts.defaultNodeHeight,
    opts.nodeSep
  );

  // --- Map-processor placement pass ----------------------------------------
  // Park each processor node directly BELOW its owning map node, aligned on the
  // cross axis, one node-height + gap down. This keeps the per-chunk processor
  // visually attached to its map node (connection leaving the map node's
  // bottom) instead of drifting back to rank 0. Runs after the anti-crossing
  // pass so it parks relative to the owner's FINAL position.
  placeMapProcessorsBelow(
    layoutable,
    processorOwners,
    center,
    opts.defaultNodeWidth,
    opts.defaultNodeHeight,
    opts.direction
  );

  const layoutedNodes = nodes.map((node) => {
    if (!isLayoutable(node)) return node;
    const pos = center.get(node.id);
    if (!pos) return node; // defensive: node dropped from the graph
    const { width, height } = nodeSize(node, opts.defaultNodeWidth, opts.defaultNodeHeight);
    return {
      ...node,
      position: { x: pos.x - width / 2, y: pos.y - height / 2 },
      sourcePosition,
      targetPosition,
    } as Node;
  });

  return { nodes: layoutedNodes, edges };
}

/** Zero-based vertical index of an output handle on a node (top = 0). */
function outputHandleIndex(node: Node | undefined, handleId: string | null | undefined): number {
  if (!node || handleId == null) return Number.POSITIVE_INFINITY;
  const data = node.data as
    { config?: { outputs?: Array<{ id?: string }>; dynamicOutputs?: unknown } } | undefined;
  const outputs = data?.config?.outputs;
  if (!Array.isArray(outputs)) return Number.POSITIVE_INFINITY;
  const idx = outputs.findIndex((o) => o?.id === handleId);
  return idx >= 0 ? idx : Number.POSITIVE_INFINITY;
}

/**
 * Minimize edge crossings across the WHOLE DAG by ordering each rank with a
 * barycenter sweep, mutating the `center` map in place.
 *
 * Why a sweep and not a per-rank local fix: fixing only the rank directly below
 * a multi-output node stops those two edges crossing, but the NEXT rank was
 * still ordered by Dagre and its parents' (now-reordered) positions, so the
 * edges crossed again one column later (reported live: WebVTT/Poster fixed, but
 * Register-Poster/Register-Scrub then crossed). Ordering each rank by the mean
 * cross-position of its already-placed neighbours propagates a fixed order
 * downstream (and upstream), so a node only crosses when the graph genuinely
 * forces it.
 *
 * Passes: forward (order each rank by its PARENTS), backward (by CHILDREN),
 * forward again to settle. Within a rank, ties break on the source-handle
 * index of the primary inbound edge, so a target wired to a higher output
 * handle sits above one wired to a lower handle of the same parent. Only the
 * cross-axis slots Dagre already assigned are permuted — ranks, spacing, and
 * the occupied slot set are unchanged, so no overlaps are introduced.
 */
function reorderRanksByHandleOrder(
  layoutable: Node[],
  edges: Edge[],
  center: Map<string, { x: number; y: number }>,
  direction: LayoutDirection
): void {
  const horizontal = direction === 'LR' || direction === 'RL';
  const crossKey = horizontal ? 'y' : 'x';
  const rankKey = horizontal ? 'x' : 'y';

  const nodeById = new Map(layoutable.map((n) => [n.id, n]));
  const idSet = new Set(layoutable.map((n) => n.id));

  // Adjacency (only between laid-out nodes). `parents` also records the source
  // handle index so ties can honour output-handle order.
  const parents = new Map<string, Array<{ id: string; handleIdx: number }>>();
  const children = new Map<string, string[]>();
  for (const id of idSet) {
    parents.set(id, []);
    children.set(id, []);
  }
  for (const edge of edges) {
    if (!idSet.has(edge.source) || !idSet.has(edge.target)) continue;
    const handleIdx = outputHandleIndex(nodeById.get(edge.source), edge.sourceHandle);
    parents.get(edge.target)!.push({ id: edge.source, handleIdx });
    children.get(edge.source)!.push(edge.target);
  }

  // Ranks as ordered buckets of node ids (ascending rank coordinate).
  const rankOf = new Map<string, number>();
  const rankBuckets = new Map<number, string[]>();
  for (const node of layoutable) {
    const c = center.get(node.id);
    if (!c) continue;
    const bucket = Math.round(c[rankKey]);
    rankOf.set(node.id, bucket);
    (rankBuckets.get(bucket) ?? rankBuckets.set(bucket, []).get(bucket)!).push(node.id);
  }
  const rankKeys = [...rankBuckets.keys()].sort((a, b) => a - b);
  if (rankKeys.length === 0) return;

  const cross = (id: string) => center.get(id)![crossKey];

  /** Reassign a rank's existing slots to its ids in the given order. */
  const applyOrder = (ids: string[]) => {
    const slots = ids.map((id) => cross(id)).sort((a, b) => a - b);
    ids.forEach((id, i) => {
      const c = center.get(id)!;
      center.set(id, horizontal ? { x: c.x, y: slots[i] } : { x: slots[i], y: c.y });
    });
  };

  /**
   * Order one rank by the barycenter of its neighbours in `neighbourDir`
   * (parents or children), tie-broken by the primary source-handle index and a
   * stable id hash. Nodes with no neighbours hold their current position.
   */
  const orderRankBy = (ids: string[], neighbourDir: 'parents' | 'children') => {
    if (ids.length < 2) return;
    const currentCross = new Map(ids.map((id) => [id, cross(id)]));
    const keyed = ids.map((id) => {
      const neigh =
        neighbourDir === 'parents' ? parents.get(id)!.map((p) => p.id) : children.get(id)!;
      const positions = neigh.map((nid) => center.get(nid)![crossKey]);
      const bary =
        positions.length > 0
          ? positions.reduce((s, v) => s + v, 0) / positions.length
          : currentCross.get(id)!; // no neighbours → stay put
      // Handle-index tiebreak only meaningful for the parents pass.
      const handleTie =
        neighbourDir === 'parents'
          ? Math.min(Number.POSITIVE_INFINITY, ...parents.get(id)!.map((p) => p.handleIdx))
          : 0;
      return { id, key: [bary, handleTie, hashId(id)] as [number, number, number] };
    });
    keyed.sort((a, b) => compareKey(a.key, b.key));
    applyOrder(keyed.map((k) => k.id));
  };

  // Forward (by parents), backward (by children), forward again to settle.
  for (let i = 1; i < rankKeys.length; i++) orderRankBy(rankBuckets.get(rankKeys[i])!, 'parents');
  for (let i = rankKeys.length - 2; i >= 0; i--)
    orderRankBy(rankBuckets.get(rankKeys[i])!, 'children');
  for (let i = 1; i < rankKeys.length; i++) orderRankBy(rankBuckets.get(rankKeys[i])!, 'parents');
}

/**
 * Straighten linear tails: snap a node onto its parent's cross-axis position
 * when the two form a 1:1 link (the node's only parent, and that parent's only
 * child), so a source and its sole destination render on one straight line —
 * "parallel unless they have to move."
 *
 * Why this is needed on top of the barycenter sweep: `applyOrder` only ever
 * PERMUTES the slots Dagre already assigned WITHIN a rank. If Dagre parked a
 * rank's nodes at, say, {top, middle} while their sole parents sit at
 * {middle, bottom}, no permutation of {top, middle} can put a sole child on its
 * parent's row — the child is stranded one row up and its edge slopes for no
 * structural reason (the reported "last two nodes shifted up a row" bug). This
 * pass fixes exactly that by MOVING (not just permuting) such a node to its
 * parent's cross position.
 *
 * Conservative by construction — a node is only moved when ALL hold:
 *   • it has exactly one parent and that parent has exactly one child (a true
 *     1:1 tail, so there is a single unambiguous line to sit on);
 *   • the target position is clear — no other node already in that rank is
 *     within one node-extent + separation of it (so we never introduce an
 *     overlap or collapse two nodes onto the same row);
 *   • the move does not reorder the rank (the node keeps its rank-relative
 *     order), so the anti-crossing work is preserved.
 * Everything else keeps the position the sweep gave it.
 *
 * Ranks are processed in flow order so a straightened node can carry its line
 * forward to its own sole child on the next rank.
 */
function straightenLinearTails(
  layoutable: Node[],
  edges: Edge[],
  center: Map<string, { x: number; y: number }>,
  direction: LayoutDirection,
  fallbackW: number,
  fallbackH: number,
  nodeSep: number
): void {
  const horizontal = direction === 'LR' || direction === 'RL';
  const crossKey = horizontal ? 'y' : 'x';
  const rankKey = horizontal ? 'x' : 'y';

  const nodeById = new Map(layoutable.map((n) => [n.id, n]));
  const idSet = new Set(layoutable.map((n) => n.id));

  // 1:1 adjacency: single parent per node, single child per node.
  const parentsOf = new Map<string, string[]>();
  const childrenOf = new Map<string, string[]>();
  for (const id of idSet) {
    parentsOf.set(id, []);
    childrenOf.set(id, []);
  }
  for (const edge of edges) {
    if (!idSet.has(edge.source) || !idSet.has(edge.target)) continue;
    parentsOf.get(edge.target)!.push(edge.source);
    childrenOf.get(edge.source)!.push(edge.target);
  }

  // The cross-extent (height for LR/RL, width for TB/BT) of a node.
  const extent = (id: string): number => {
    const size = nodeSize(nodeById.get(id)!, fallbackW, fallbackH);
    return horizontal ? size.height : size.width;
  };

  // Ranks as buckets keyed by rounded rank coordinate, processed in flow order.
  const rankBuckets = new Map<number, string[]>();
  for (const node of layoutable) {
    const c = center.get(node.id);
    if (!c) continue;
    const bucket = Math.round(c[rankKey]);
    (rankBuckets.get(bucket) ?? rankBuckets.set(bucket, []).get(bucket)!).push(node.id);
  }
  const rankKeys = [...rankBuckets.keys()].sort((a, b) => a - b);

  const crossOf = (id: string) => center.get(id)![crossKey];
  const setCross = (id: string, value: number) => {
    const c = center.get(id)!;
    center.set(id, horizontal ? { x: c.x, y: value } : { x: value, y: c.y });
  };

  for (const rankKeyValue of rankKeys) {
    const ids = rankBuckets.get(rankKeyValue)!;
    for (const id of ids) {
      const parents = parentsOf.get(id)!;
      if (parents.length !== 1) continue; // not a sole-parent tail
      const parent = parents[0];
      if (childrenOf.get(parent)?.length !== 1) continue; // parent has other children
      const parentPos = center.get(parent);
      if (!parentPos) continue;

      const target = parentPos[crossKey];
      const current = crossOf(id);
      if (Math.abs(target - current) < 0.5) continue; // already aligned

      // Reject the move if it would not preserve this rank's order or would
      // collide with another node already in the rank.
      const half = extent(id) / 2;
      let blocked = false;
      for (const other of ids) {
        if (other === id) continue;
        const otherCross = crossOf(other);
        const minGap = half + extent(other) / 2 + nodeSep;
        // Collision: the target sits too close to an existing node.
        if (Math.abs(target - otherCross) < minGap - 0.5) {
          blocked = true;
          break;
        }
        // Order preservation: a node below must stay below, above stay above.
        const wasBelow = otherCross > current;
        const wouldBeBelow = otherCross > target;
        if (wasBelow !== wouldBeBelow) {
          blocked = true;
          break;
        }
      }
      if (blocked) continue;

      setCross(id, target);
    }
  }
}

/**
 * Park each map-items processor node directly beneath its owning map node.
 *
 * The processor is edgeless by design, so it never earned a Dagre position of
 * its own (it was excluded from ranking). We give it one here: same cross-axis
 * center as its owner, parked one owner-height + gap further down the cross
 * axis, so the pair reads as a unit and the derived "runs per chunk" link
 * leaves the owner's bottom. Mutates `center` in place, adding the processor's
 * entry. If an owner has no position (defensive), the processor is left out and
 * the caller's node map falls back to its authored position.
 *
 * Cross axis is Y for horizontal flows (LR/RL) and X for vertical flows
 * (TB/BT); "below" always means further along the cross axis.
 */
function placeMapProcessorsBelow(
  layoutable: Node[],
  processorOwners: Map<string, string>,
  center: Map<string, { x: number; y: number }>,
  fallbackW: number,
  fallbackH: number,
  direction: LayoutDirection
): void {
  if (processorOwners.size === 0) return;
  const horizontal = direction === 'LR' || direction === 'RL';
  const nodeById = new Map(layoutable.map((n) => [n.id, n]));

  for (const [processorId, ownerId] of processorOwners) {
    const ownerCenter = center.get(ownerId);
    const ownerNode = nodeById.get(ownerId);
    const processorNode = nodeById.get(processorId);
    if (!ownerCenter || !ownerNode || !processorNode) continue;

    const owner = nodeSize(ownerNode, fallbackW, fallbackH);
    const proc = nodeSize(processorNode, fallbackW, fallbackH);
    // For a horizontal flow the cross axis is Y and the two boxes stack
    // vertically; the offset separates their facing edges by MAP_PROCESSOR_GAP.
    // For a vertical flow the same gap applies along the owner's height.
    const ownerSpan = horizontal ? owner.height : owner.width;
    const procSpan = horizontal ? proc.height : proc.width;
    const offset = ownerSpan / 2 + MAP_PROCESSOR_GAP + procSpan / 2;
    center.set(
      processorId,
      horizontal
        ? { x: ownerCenter.x, y: ownerCenter.y + offset }
        : { x: ownerCenter.x + offset, y: ownerCenter.y }
    );
  }
}

/** Lexicographic compare of a 3-tuple ordering key. */
function compareKey(a: [number, number, number], b: [number, number, number]): number {
  return a[0] - b[0] || a[1] - b[1] || a[2] - b[2];
}

/** Small stable numeric hash of a node id, for deterministic tie-breaking. */
function hashId(id: string): number {
  let h = 0;
  for (let i = 0; i < id.length; i++) h = (h * 31 + id.charCodeAt(i)) | 0;
  return h;
}

/**
 * Whether any two layoutable nodes overlap (axis-aligned bounding boxes).
 *
 * Used by Replay to decide whether to auto-reflow: a snapshot with clean
 * authored positions is left exactly as-is; one with colliding boxes is tidied.
 */
export function hasOverlappingNodes(nodes: Node[], options: OverlapOptions = {}): boolean {
  const fallbackW = options.defaultNodeWidth ?? DEFAULTS.defaultNodeWidth;
  const fallbackH = options.defaultNodeHeight ?? DEFAULTS.defaultNodeHeight;
  const tolerance = options.tolerance ?? 1;

  const boxes = nodes.filter(isLayoutable).map((node) => {
    const { width, height } = nodeSize(node, fallbackW, fallbackH);
    return {
      left: node.position.x,
      top: node.position.y,
      right: node.position.x + width,
      bottom: node.position.y + height,
    };
  });

  for (let i = 0; i < boxes.length; i++) {
    for (let j = i + 1; j < boxes.length; j++) {
      const a = boxes[i];
      const b = boxes[j];
      const overlapX = Math.min(a.right, b.right) - Math.max(a.left, b.left);
      const overlapY = Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top);
      if (overlapX > tolerance && overlapY > tolerance) return true;
    }
  }
  return false;
}

/**
 * Whether the graph has degenerate positioning — all/most layoutable nodes at
 * the same point (typically the serializer's `(0,0)` fallback for nodes that
 * never had a stored position). Two or more coincident nodes is enough.
 */
export function needsAutoLayout(nodes: Node[]): boolean {
  const layoutable = nodes.filter(isLayoutable);
  if (layoutable.length < 2) return false;
  const seen = new Set<string>();
  for (const node of layoutable) {
    // Round to the nearest px so floating dust doesn't hide a true coincidence.
    const key = `${Math.round(node.position.x)},${Math.round(node.position.y)}`;
    if (seen.has(key)) return true;
    seen.add(key);
  }
  return false;
}

/**
 * Convenience for read-only surfaces: reflow ONLY when the current positions
 * are degenerate or overlapping, otherwise return the graph untouched. The
 * `changed` flag lets callers skip redundant work / preserve node identity.
 */
export function autoLayoutIfNeeded(
  nodes: Node[],
  edges: Edge[],
  options: LayoutOptions & OverlapOptions = {}
): { nodes: Node[]; edges: Edge[]; changed: boolean } {
  const overlapOpts: OverlapOptions = {
    defaultNodeWidth: options.defaultNodeWidth,
    defaultNodeHeight: options.defaultNodeHeight,
    tolerance: options.tolerance,
  };
  if (!needsAutoLayout(nodes) && !hasOverlappingNodes(nodes, overlapOpts)) {
    return { nodes, edges, changed: false };
  }
  const laid = getLayoutedElements(nodes, edges, options);
  return { ...laid, changed: true };
}

/**
 * The editor's layout-on-open rule: a pipeline whose stored positions overlap
 * or coincide is shown auto-organized; one with a clean layout is shown exactly
 * as stored.
 *
 * Why on OPEN and not at import: the shipped templates carry hand-written
 * coordinates packed tighter than a node renders (columns 280px apart for a node
 * up to 300px wide, rows as close as 100px for a 148px-tall node), so most of
 * them arrive overlapping. Fixing that at read time repairs every installed
 * pipeline at once, with no new template versions and no data migration.
 *
 * A layout a person arranged and saved does not overlap, so it is returned
 * untouched — that is what keeps a saved arrangement on the next open. The
 * caller loads the result as the saved baseline, so tidying is never an edit:
 * nothing is written until the user saves for their own reasons, at which point
 * the tidy positions are what get saved.
 *
 * Nodes are unmeasured at load, so overlap is judged at the widest a node can
 * render ({@link FALLBACK_NODE_WIDTH}) — the same assumption the run view uses.
 */
export function layoutOnOpen<N extends Node>(
  nodes: N[],
  edges: Edge[]
): { nodes: N[]; changed: boolean } {
  const { nodes: laid, changed } = autoLayoutIfNeeded(nodes, edges, EDITOR_LAYOUT_OPTIONS);
  return { nodes: laid as N[], changed };
}
