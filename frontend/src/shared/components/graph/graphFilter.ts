/**
 * Narrowing a neighbourhood that has already been read.
 *
 * ## Why this filters IN MEMORY rather than re-querying
 *
 * The modal's relationship-type chips are query parameters: pressing one re-walks the
 * graph server-side. That is right for the modal, where the chip also bounds the WALK and
 * so can reach nodes a narrower response never carried — but it makes every chip press a
 * traversal, and it means the vocabulary has to be remembered from an earlier unfiltered
 * response or the chips delete themselves as you use them.
 *
 * An inline panel wants the opposite trade: the reader is sifting a neighbourhood they can
 * already see, so filtering is instant, reversible and free, and the vocabulary is simply
 * what is on screen. Nothing is hidden that a re-read would reveal, because the set being
 * filtered is exactly the set that was fetched.
 *
 * ## Filtering edges ORPHANS nodes, and orphans must go
 *
 * Dropping every `crewedBy` edge leaves the crew members floating with nothing attached —
 * present in the payload, connected to nothing on screen, and no longer explaining why
 * they are there. So after the edges are cut, the walk runs again over what survives and
 * anything no longer reachable from the focus is dropped with them. The focus itself
 * always stays: it is the thing the page is about, and a canvas without it is not a
 * narrowed neighbourhood, it is a different subject.
 *
 * The result is a `GraphNeighbourhood` like any other, so the layout, the row model and
 * the canvas need to know nothing about filtering.
 */

import { hopDepths } from './graphLayout';
import type { GraphNeighbourhood } from './types';

export interface GraphFilterSelection {
  /** Relationship types to keep. EMPTY means every type — not "none". */
  types: readonly string[];
  /** Node kinds to keep. EMPTY means every kind. */
  kinds: readonly string[];
}

export const NO_GRAPH_FILTER: GraphFilterSelection = { types: [], kinds: [] };

/** Whether a selection would change anything, so callers can skip the work and say so. */
export function isFiltering(selection: GraphFilterSelection): boolean {
  return selection.types.length > 0 || selection.kinds.length > 0;
}

/**
 * The vocabulary a filter bar should offer, learned from the graph on screen.
 *
 * Sorted, and counted: a chip that says how many edges it governs lets a reader predict
 * what pressing it does. Kinds are counted in nodes, types in edges, because that is what
 * each one selects.
 */
export function graphFilterVocabulary(graph: GraphNeighbourhood | undefined): {
  types: { value: string; count: number }[];
  kinds: { value: string; count: number }[];
} {
  const types = new Map<string, number>();
  const kinds = new Map<string, number>();
  for (const edge of Array.isArray(graph?.edges) ? graph.edges : []) {
    if (!edge.relationshipType) continue;
    types.set(edge.relationshipType, (types.get(edge.relationshipType) ?? 0) + 1);
  }
  for (const node of Array.isArray(graph?.nodes) ? graph.nodes : []) {
    if (!node.kind) continue;
    kinds.set(node.kind, (kinds.get(node.kind) ?? 0) + 1);
  }
  const entries = (map: Map<string, number>) =>
    [...map.entries()]
      .map(([value, count]) => ({ value, count }))
      .sort((a, b) => a.value.localeCompare(b.value));
  return { types: entries(types), kinds: entries(kinds) };
}

/**
 * Apply a selection to a neighbourhood.
 *
 * Returns the SAME object when nothing is selected, so an unfiltered surface does no work
 * and its memoised layout is not invalidated on every render.
 */
export function filterNeighbourhood(
  graph: GraphNeighbourhood | undefined,
  focusId: string,
  selection: GraphFilterSelection
): GraphNeighbourhood | undefined {
  if (!graph || !isFiltering(selection)) return graph;

  const keepType =
    selection.types.length === 0 ? () => true : (type: string) => selection.types.includes(type);
  const keepKind =
    selection.kinds.length === 0 ? () => true : (kind: string) => selection.kinds.includes(kind);

  const nodes = Array.isArray(graph.nodes) ? graph.nodes : [];
  const edges = Array.isArray(graph.edges) ? graph.edges : [];

  // The focus survives its own kind filter: hiding assets must not hide the asset whose
  // page this is.
  const allowed = new Set(
    nodes.filter((node) => node.id === focusId || keepKind(node.kind)).map((node) => node.id)
  );
  const survivingEdges = edges.filter(
    (edge) =>
      keepType(edge.relationshipType) && allowed.has(edge.source) && allowed.has(edge.target)
  );

  // Re-walk what is left: a node whose only edge was cut is no longer part of this
  // neighbourhood, and drawing it would be a claim of connection that no line supports.
  const candidates = nodes.filter((node) => allowed.has(node.id));
  const reachable = hopDepths(candidates, survivingEdges, focusId);
  const survivingNodes = candidates.filter((node) => node.id === focusId || reachable.has(node.id));

  return { ...graph, nodes: survivingNodes, edges: survivingEdges };
}
