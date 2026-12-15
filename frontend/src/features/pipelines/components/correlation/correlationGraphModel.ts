/**
 * Correlation graph model — pure layout and collapse rules for the run chain view.
 *
 * Kept free of React and xyflow so the decisions here are testable as functions:
 *
 * - LAYOUT is layered by causal depth: a node's column is one past the deepest
 *   node with a drawn edge INTO it (roots are column 0). Only DRAWN edges place a
 *   node — an unresolved cause leaves a run in column 0 as a root, which is the
 *   honest picture rather than a guess at where it "should" hang.
 * - COLLAPSE above `COLLAPSE_THRESHOLD` nodes: within a column, executions of the
 *   same pipeline fold into one group node carrying the per-status counts, and a
 *   group expands progressively (per group, not all at once). Edges to/from a
 *   folded execution re-target the group so nothing disappears.
 * - The TABLE alternative renders the same rows this module produces, so the two
 *   views cannot disagree about what is in the run chain.
 */

import { formatRunTimestamp } from '../runStepModel';
import type { CorrelationEdge, CorrelationGraph, CorrelationNode } from '../../api/correlations';

/** xyflow stays readable up to about this many nodes; above it, fold by pipeline. */
export const COLLAPSE_THRESHOLD = 40;

/** Layout grid, in canvas pixels. */
// 288, not 240: at 240 a name of ordinary length ("Default-Video-Pipeline") was
// cut to "Default-Video-Pi…" beside its status badge.
export const NODE_WIDTH = 288;
export const NODE_HEIGHT = 84;
export const COLUMN_GAP = 96;
export const ROW_GAP = 24;

export interface LayoutNode {
  executionId: string;
  depth: number;
  row: number;
  x: number;
  y: number;
}

/**
 * Column per node from the drawn edges, longest-path from the roots.
 *
 * Cycles cannot occur in an honest graph (a run cannot cause its own cause), but
 * a malformed one must not hang the browser, so the walk is bounded by node count.
 */
export function assignDepths(graph: CorrelationGraph): Map<string, number> {
  const depth = new Map<string, number>();
  for (const node of graph.nodes) depth.set(node.executionId, 0);

  const outgoing = new Map<string, string[]>();
  for (const edge of graph.edges) {
    if (!depth.has(edge.fromExecutionId) || !depth.has(edge.toExecutionId)) continue;
    const list = outgoing.get(edge.fromExecutionId) ?? [];
    list.push(edge.toExecutionId);
    outgoing.set(edge.fromExecutionId, list);
  }

  // Relax edges at most |V| times — a longest-path over a DAG, bounded for safety.
  const bound = graph.nodes.length;
  for (let pass = 0; pass < bound; pass += 1) {
    let changed = false;
    for (const [from, targets] of outgoing) {
      const next = (depth.get(from) ?? 0) + 1;
      for (const to of targets) {
        if ((depth.get(to) ?? 0) < next) {
          depth.set(to, next);
          changed = true;
        }
      }
    }
    if (!changed) break;
  }
  return depth;
}

function byStartThenId(a: CorrelationNode, b: CorrelationNode): number {
  const at = a.startTime ?? 0;
  const bt = b.startTime ?? 0;
  if (at !== bt) return at - bt;
  return a.executionId.localeCompare(b.executionId);
}

/** Position every node on the layered grid, rows ordered by start time. */
export function layoutNodes(graph: CorrelationGraph): LayoutNode[] {
  const depths = assignDepths(graph);
  const columns = new Map<number, CorrelationNode[]>();
  for (const node of graph.nodes) {
    const d = depths.get(node.executionId) ?? 0;
    const col = columns.get(d) ?? [];
    col.push(node);
    columns.set(d, col);
  }
  const out: LayoutNode[] = [];
  for (const [depth, members] of columns) {
    members.sort(byStartThenId);
    members.forEach((node, row) => {
      out.push({
        executionId: node.executionId,
        depth,
        row,
        x: depth * (NODE_WIDTH + COLUMN_GAP),
        y: row * (NODE_HEIGHT + ROW_GAP),
      });
    });
  }
  return out;
}

// Collapse

export interface CollapsedGroup {
  /** Stable id: `group:{depth}:{pipelineId}`. */
  groupId: string;
  depth: number;
  pipelineId: string;
  pipelineName: string | null;
  executionIds: string[];
  byStatus: Record<string, number>;
}

export interface CollapsedView {
  /** Executions rendered individually. */
  visible: CorrelationNode[];
  /** Folded groups (only when the graph is over the threshold). */
  groups: CollapsedGroup[];
  /** Edges re-targeted so a folded execution's edge lands on its group. */
  edges: Array<{ id: string; from: string; to: string; kind: CorrelationEdge['kind'] }>;
  /** True when anything is folded — the view must say so. */
  collapsed: boolean;
}

function groupIdFor(depth: number, pipelineId: string): string {
  return `group:${depth}:${pipelineId}`;
}

/**
 * Fold a large graph by (depth, pipeline), leaving `expandedGroups` unfolded.
 *
 * Below the threshold nothing folds; above it, every column folds its pipelines
 * with more than one execution. A singleton is never folded — a group of one
 * hides a node behind a click for no gain.
 */
export function collapseGraph(
  graph: CorrelationGraph,
  expandedGroups: ReadonlySet<string> = new Set()
): CollapsedView {
  const edgeOf = (edge: CorrelationEdge, from: string, to: string) => ({
    id: `${edge.kind}:${edge.fromExecutionId}->${edge.toExecutionId}`,
    from,
    to,
    kind: edge.kind,
  });

  if (graph.nodes.length <= COLLAPSE_THRESHOLD) {
    return {
      visible: graph.nodes,
      groups: [],
      edges: graph.edges.map((e) => edgeOf(e, e.fromExecutionId, e.toExecutionId)),
      collapsed: false,
    };
  }

  const depths = assignDepths(graph);
  const buckets = new Map<string, CorrelationNode[]>();
  for (const node of graph.nodes) {
    const key = groupIdFor(depths.get(node.executionId) ?? 0, node.pipelineId ?? '?');
    const list = buckets.get(key) ?? [];
    list.push(node);
    buckets.set(key, list);
  }

  const visible: CorrelationNode[] = [];
  const groups: CollapsedGroup[] = [];
  const owner = new Map<string, string>(); // executionId -> groupId when folded
  for (const [groupId, members] of buckets) {
    if (members.length < 2 || expandedGroups.has(groupId)) {
      visible.push(...members);
      continue;
    }
    const byStatus: Record<string, number> = {};
    for (const m of members) byStatus[m.status] = (byStatus[m.status] ?? 0) + 1;
    members.sort(byStartThenId);
    groups.push({
      groupId,
      depth: depths.get(members[0].executionId) ?? 0,
      pipelineId: members[0].pipelineId ?? '?',
      pipelineName: members[0].pipelineName,
      executionIds: members.map((m) => m.executionId),
      byStatus,
    });
    for (const m of members) owner.set(m.executionId, groupId);
  }

  // Re-target and deduplicate: N folded consumers of one producer become ONE edge.
  const seen = new Set<string>();
  const edges: CollapsedView['edges'] = [];
  for (const edge of graph.edges) {
    const from = owner.get(edge.fromExecutionId) ?? edge.fromExecutionId;
    const to = owner.get(edge.toExecutionId) ?? edge.toExecutionId;
    if (from === to) continue; // both ends folded into the same group
    const key = `${edge.kind}:${from}->${to}`;
    if (seen.has(key)) continue;
    seen.add(key);
    edges.push({ id: key, from, to, kind: edge.kind });
  }

  return { visible, groups, edges, collapsed: groups.length > 0 };
}

/**
 * Position the collapsed view: groups sit in their column like a node would.
 * Returns x/y keyed by node or group id.
 */
export function layoutCollapsed(
  graph: CorrelationGraph,
  view: CollapsedView
): Map<string, { x: number; y: number; depth: number }> {
  const depths = assignDepths(graph);
  const columns = new Map<number, Array<{ id: string; sort: number; tie: string }>>();
  for (const node of view.visible) {
    const d = depths.get(node.executionId) ?? 0;
    const col = columns.get(d) ?? [];
    col.push({ id: node.executionId, sort: node.startTime ?? 0, tie: node.executionId });
    columns.set(d, col);
  }
  for (const group of view.groups) {
    const col = columns.get(group.depth) ?? [];
    const first = graph.nodes.find((n) => n.executionId === group.executionIds[0]);
    col.push({ id: group.groupId, sort: first?.startTime ?? 0, tie: group.groupId });
    columns.set(group.depth, col);
  }
  const out = new Map<string, { x: number; y: number; depth: number }>();
  for (const [depth, members] of columns) {
    members.sort((a, b) => (a.sort !== b.sort ? a.sort - b.sort : a.tie.localeCompare(b.tie)));
    members.forEach((m, row) => {
      out.set(m.id, {
        depth,
        x: depth * (NODE_WIDTH + COLUMN_GAP),
        y: row * (NODE_HEIGHT + ROW_GAP),
      });
    });
  }
  return out;
}

// Table rows

export interface CorrelationRow {
  node: CorrelationNode;
  depth: number;
  /** The drawn edge into this node, if any (its cause or parent). */
  from: { executionId: string; kind: CorrelationEdge['kind'] } | null;
  /**
   * The run at the other end of `from`, so the table can NAME it (pipeline name)
   * instead of printing its execution id. Always in the graph when `from` is set:
   * an edge is only drawn between two nodes the server returned.
   */
  fromNode: CorrelationNode | null;
}

/**
 * A run's human-facing name: the pipeline it ran, falling back to the pipeline
 * id, then the execution id — the same order every label in this view uses.
 */
export function runLabel(node: CorrelationNode): string {
  return node.pipelineName ?? node.pipelineId ?? node.executionId;
}

/** The same nodes and edges as the canvas, as ordered rows (depth, then start). */
export function tableRows(graph: CorrelationGraph): CorrelationRow[] {
  const depths = assignDepths(graph);
  const byId = new Map(graph.nodes.map((n) => [n.executionId, n] as const));
  const incoming = new Map<string, CorrelationRow['from']>();
  for (const edge of graph.edges) {
    // A node has at most one drawn incoming edge in an honest graph; a spawn and
    // a cause on the same node prefer the cause (it is the chain's edge).
    const current = incoming.get(edge.toExecutionId);
    if (!current || (current.kind === 'spawn' && edge.kind === 'cause')) {
      incoming.set(edge.toExecutionId, { executionId: edge.fromExecutionId, kind: edge.kind });
    }
  }
  return [...graph.nodes]
    .map((node) => {
      const from = incoming.get(node.executionId) ?? null;
      return {
        node,
        depth: depths.get(node.executionId) ?? 0,
        from,
        fromNode: from ? (byId.get(from.executionId) ?? null) : null,
      };
    })
    .sort((a, b) => (a.depth !== b.depth ? a.depth - b.depth : byStartThenId(a.node, b.node)));
}

// Accessible names

/** What a screen reader hears for one run: pipeline, status, start. */
export function describeExecution(
  node: CorrelationNode,
  t: (key: string, opts?: Record<string, unknown>) => string
): string {
  return t('PIPELINES.CORRELATIONS.NODE_LABEL', {
    pipeline: node.pipelineName ?? node.pipelineId ?? node.executionId,
    status: t(`PIPELINES.EXECUTIONS.STATUS.${node.status.toUpperCase()}`),
    started: node.startTime ? formatRunTimestamp(node.startTime) : '—',
  });
}
