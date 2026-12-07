/**
 * A neighbourhood as ROWS — the accessible twin of the canvas.
 *
 * Pure: no React, no fetching. The list renders from the SAME response the canvas
 * draws, so a mode toggle issues no request; "every node and edge renders" is this
 * module's half of that promise, which is why it is total by construction rather
 * than by inspection.
 *
 * ## One row per EDGE, plus the two rows an edge list would silently lose
 *
 * A relationship table's row is a relationship, so the spine is one row per edge.
 * That alone is NOT "every node and edge":
 *
 * - **the focus** is never the far end of anything, so it appears in no edge row's
 *   subject cell. It gets an explicit head row — hop 0, no relationship — which also
 *   gives the table a "you are here" anchor to read from.
 * - **a node no shipped edge reaches** would vanish entirely. A reachability walk
 *   means a node arrives WITH the edge that reached it, so this should be
 *   unreachable in practice; `layoutGraph` makes the same allowance (outermost ring
 *   rather than dropped) for the same reason. The rule is the one that matters: **the
 *   surface must never silently omit something the payload listed**, so anything not
 *   covered by an edge row gets a `detached` row.
 *
 * The invariant is therefore checkable in one line — every `graph.nodes[i].id`
 * appears as some row's `subject.id`.
 *
 * ## Which end of an edge is the row about
 *
 * The **subject** is the endpoint FARTHER from the focus (the node the edge
 * reached); the **anchor** is the nearer one. So a depth-1 row is about the
 * neighbour and hangs off the focus, and a depth-2 row is about the far node and
 * names the depth-1 node it hangs off — without that, a depth-2 row reads
 * "Lisbon · partOf" and the reader cannot tell part of *what*. Ties (two nodes at
 * the same hop, joined to each other) fall back to the edge's own orientation, so
 * the row reads source → target.
 *
 * ## `direction` is SUBJECT-relative here, and a relationship table's is PAGE-relative
 *
 * A deliberate difference, not drift. A detail page's relationship table names the
 * *counterpart* and takes direction from the *page entity*, because the page entity
 * is the implicit subject of every row. Here the named cell IS the counterpart, and
 * the columns read left to right as `NAME · direction · relationship · … ·
 * CONNECTED TO`. Anchor-relative labelling would print "outgoing" on an edge that
 * *arrives* at the named row — the reader would have to invert every arrow mentally.
 * So `outgoing` means the named node is the edge's `source`, which is the only
 * labelling that reads correctly in this column order.
 */

import { hopDepths } from './graphLayout';
import type { GraphEdge, GraphNeighbourhood, GraphNode } from './types';

export type GraphRowKind = 'focus' | 'edge' | 'detached';

/** Relative to the row's SUBJECT — see the module doc. */
export type GraphRowDirection = 'outgoing' | 'incoming';

export interface GraphListRow {
  /** Stable React key. Namespaced by kind so an edge id and a node id cannot collide. */
  key: string;
  kind: GraphRowKind;
  /** The node this row is ABOUT. */
  subject: GraphNode;
  /** Hops from the focus, or `null` when the shipped edges do not reach it. */
  hop: number | null;
  /** `null` on the focus and detached rows — they describe a node, not a relationship. */
  edge: GraphEdge | null;
  direction: GraphRowDirection | null;
  /** The nearer endpoint: what `subject` hangs off. `null` when there is no edge. */
  anchor: GraphNode | null;
  /**
   * Whether THIS row is the one that reports the subject's withheld-edge count.
   *
   * `undisplayedEdgeCount` is a per-NODE quantity and the canvas draws exactly one
   * `+N` chip per node, but a node gets one ROW per relationship it arrived on. So
   * rendering it on every row makes a two-row node say "4 more relationships are not
   * shown" twice, whose natural reading is eight. True on exactly one row per
   * subject — the first in final sort order — so the list states the count once,
   * like the canvas.
   */
  showsWithheld: boolean;
}

/**
 * Sort rank for an unreachable node.
 *
 * A finite sentinel, deliberately NOT `Infinity`: `Infinity - Infinity` is `NaN`, and
 * a comparator that returns `NaN` for two unreachable rows is an unstable sort — the
 * list would reorder itself between renders of identical data.
 */
const UNREACHABLE_RANK = Number.MAX_SAFE_INTEGER;

/** Total ordering key for a node: its title, or its id when it has none. */
function subjectKey(node: GraphNode): string {
  return ((node.title ?? '') || node.id).toLowerCase();
}

/**
 * Build the list rows for a neighbourhood.
 *
 * Deterministic: rows are ordered by hop, then subject title, then relationship
 * type, then edge id — so the same payload produces the same table twice, the same
 * guarantee `layoutGraph` gives the canvas by sorting on id.
 */
export function buildGraphList(
  graph: GraphNeighbourhood | undefined,
  focusId: string
): GraphListRow[] {
  // Guarded field-by-field for the same reason as `layoutGraph` — not every caller
  // validates its payload, so the non-optional type buys nothing at runtime.
  if (!graph || !Array.isArray(graph.nodes) || graph.nodes.length === 0) return [];

  const byId = new Map(graph.nodes.map((node) => [node.id, node]));
  const edges = Array.isArray(graph.edges) ? graph.edges : [];
  const depths = hopDepths(graph.nodes, edges, focusId);
  const hopOf = (id: string): number | null => depths.get(id) ?? null;
  const rank = (id: string): number => depths.get(id) ?? UNREACHABLE_RANK;

  const rows: GraphListRow[] = [];
  const covered = new Set<string>();

  for (const edge of edges) {
    const source = byId.get(edge.source);
    const target = byId.get(edge.target);
    // An edge with a missing endpoint is not renderable as a row. The walk
    // guarantees both endpoints ship (it withholds the edge otherwise), and the
    // canvas drops the same edge for the same reason — so this is a defensive floor,
    // not an expected path.
    if (!source || !target) continue;

    const sourceIsAnchor = rank(edge.source) <= rank(edge.target);
    const anchor = sourceIsAnchor ? source : target;
    const subject = sourceIsAnchor ? target : source;

    rows.push({
      key: `edge:${edge.id}`,
      kind: 'edge',
      subject,
      hop: hopOf(subject.id),
      edge,
      direction: edge.source === subject.id ? 'outgoing' : 'incoming',
      anchor,
      showsWithheld: false,
    });
    covered.add(subject.id);
  }

  // Nothing the payload listed may be omitted — see the module doc.
  for (const node of graph.nodes) {
    if (node.id === focusId || covered.has(node.id)) continue;
    rows.push({
      key: `node:${node.id}`,
      kind: 'detached',
      subject: node,
      hop: hopOf(node.id),
      edge: null,
      direction: null,
      anchor: null,
      showsWithheld: false,
    });
  }

  rows.sort((a, b) => {
    const byHop = rank(a.subject.id) - rank(b.subject.id);
    if (byHop !== 0) return byHop;
    const byTitle = subjectKey(a.subject).localeCompare(subjectKey(b.subject));
    if (byTitle !== 0) return byTitle;
    const byType = (a.edge?.relationshipType ?? '').localeCompare(b.edge?.relationshipType ?? '');
    if (byType !== 0) return byType;
    return (a.edge?.id ?? '').localeCompare(b.edge?.id ?? '');
  });

  const focus = byId.get(focusId);
  const ordered: GraphListRow[] = focus
    ? [
        {
          key: `focus:${focus.id}`,
          kind: 'focus',
          subject: focus,
          hop: hopOf(focus.id) ?? 0,
          edge: null,
          direction: null,
          anchor: null,
          showsWithheld: false,
        },
        ...rows,
      ]
    : rows;

  // One report per NODE, on its first row in final order — see `showsWithheld`.
  const reported = new Set<string>();
  for (const row of ordered) {
    if (row.subject.undisplayedEdgeCount <= 0 || reported.has(row.subject.id)) continue;
    row.showsWithheld = true;
    reported.add(row.subject.id);
  }
  return ordered;
}

// The range cell

/**
 * A time anchor, classified so the cell can be LOCALIZED rather than punctuated.
 *
 * The canvas compacts the same two fields into one string (`edgeLabel`), because a
 * label beside a line has no room for a word. A table column does, and `2024-03-04`
 * alone in a column headed "Range" is genuinely ambiguous — it could be either
 * bound. So the open-ended cases become "from …" / "until …", which is translatable;
 * a bare trailing dash is not.
 */
export type EdgeRange =
  | { kind: 'none' }
  | { kind: 'both'; start: string; end: string }
  | { kind: 'from'; start: string }
  | { kind: 'until'; end: string };

/** Classify an edge's time anchor. Pure, so the three shapes are pinnable. */
export function edgeRange(edge: GraphEdge | null): EdgeRange {
  if (!edge) return { kind: 'none' };
  const start = edge.startDate ?? '';
  const end = edge.endDate ?? '';
  if (start !== '' && end !== '') return { kind: 'both', start, end };
  if (start !== '') return { kind: 'from', start };
  if (end !== '') return { kind: 'until', end };
  return { kind: 'none' };
}
