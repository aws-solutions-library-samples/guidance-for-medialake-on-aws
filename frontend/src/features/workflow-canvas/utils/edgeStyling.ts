/**
 * edgeStyling — give a connection the colour of the data it carries, and fade
 * the connections that are not part of what the user is looking at.
 *
 * The ports already say what type they are (`handleColors`), but that
 * information died the moment a port became a connection: every edge painted
 * the same flat grey. On a graph like the default video pipeline — proxy, audio
 * and frames lanes running in parallel — being able to trace "the audio path"
 * by colour is the difference between reading the graph and counting boxes.
 *
 * Decorative only: the port labels still carry the type as text, so this never
 * becomes a colour-only signal (WCAG 2.1 AA).
 */

import type { Edge } from '@xyflow/react';
import { getHandleColor } from '../config';
import type { HandleConfig, NodeData } from '../types';

/** Minimal node shape this module needs (no React Flow generics). */
export interface StyleableNode {
  id: string;
  data?: Partial<NodeData> & { dynamicOutputs?: Array<{ id: string }> };
}

/** Opacity for an edge that is not attached to the current selection. */
export const EDGE_DIMMED_OPACITY = 0.25;
/** Opacity for an ordinary (or attached) edge. */
export const EDGE_BASE_OPACITY = 0.9;
export const EDGE_BASE_WIDTH = 1.75;
/** An edge attached to the selection is thickened so the path pops. */
export const EDGE_EMPHASIS_WIDTH = 2.5;

/**
 * The data-type colour for an edge, resolved from the SOURCE handle it leaves.
 * Falls back to the theme's neutral edge colour when the handle cannot be
 * resolved (legacy graph, dynamic output, or a derived link).
 */
export function edgeTypeColor(nodes: StyleableNode[], edge: Edge): string | undefined {
  const source = nodes.find((n) => n.id === edge.source);
  if (!source) return undefined;
  const config = source.data?.config;
  const outputs: HandleConfig[] = [
    ...(config?.outputs ?? []),
    // Dynamic outputs are declared on the instance, not the manifest, and are
    // typed `any` — resolving them keeps a conditional-branch edge coloured
    // consistently rather than falling back to grey.
    ...((source.data?.dynamicOutputs ?? []).map((d) => ({
      id: d.id,
      type: 'any',
    })) as HandleConfig[]),
  ];
  if (outputs.length === 0) return undefined;
  const handle = edge.sourceHandle
    ? outputs.find((o) => o.id === edge.sourceHandle)
    : // A single-output node needs no handle id to be unambiguous.
      outputs.length === 1
      ? outputs[0]
      : undefined;
  if (!handle) return undefined;
  return getHandleColor(handle.type);
}

export interface EdgeEmphasisOptions {
  /** Ids of the currently selected nodes. Empty = nothing selected. */
  selectedNodeIds?: Set<string>;
}

/**
 * Apply the type colour and the selection emphasis to one edge, preserving any
 * style the caller already set (the derived map-processor links bring their own
 * dash and label styling, which must win).
 */
export function styleEdge(
  nodes: StyleableNode[],
  edge: Edge,
  options: EdgeEmphasisOptions = {}
): Edge {
  const selected = options.selectedNodeIds;
  const hasSelection = !!selected && selected.size > 0;
  const attached = hasSelection && (selected.has(edge.source) || selected.has(edge.target));

  const color = edgeTypeColor(nodes, edge);
  const existing = (edge.style ?? {}) as Record<string, unknown>;

  return {
    ...edge,
    style: {
      // Type colour first so an explicit caller stroke (derived links) still wins.
      ...(color ? { stroke: color } : {}),
      strokeWidth: attached ? EDGE_EMPHASIS_WIDTH : EDGE_BASE_WIDTH,
      // With a selection, everything not touching it recedes so the selected
      // node's own path is readable through a dense graph.
      opacity: hasSelection && !attached ? EDGE_DIMMED_OPACITY : EDGE_BASE_OPACITY,
      ...existing,
    },
  };
}

/** Apply {@link styleEdge} across a list. */
export function styleEdges(
  nodes: StyleableNode[],
  edges: Edge[],
  options: EdgeEmphasisOptions = {}
): Edge[] {
  return edges.map((edge) => styleEdge(nodes, edge, options));
}
