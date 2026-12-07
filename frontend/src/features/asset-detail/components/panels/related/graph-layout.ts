/**
 * Radial 1-hop layout for the relationship graph modal.
 */

import type { AssetGraph, GraphNode } from '../../../api/graph';

export const VIEW_W = 720;
export const VIEW_H = 480;
export const RADIUS = 170;

export interface PositionedNode extends GraphNode {
  x: number;
  y: number;
  isCenter: boolean;
  /**
   * The asset or entity id, as opposed to `id`, which is the graph's own vertex id.
   *
   * The two are different and both are needed: edges reference vertex ids, so `id`
   * wires the lines, while navigation and "which of these is the asset I opened"
   * need the domain id. Matching the centre against `id` silently never matched —
   * the centre node was dropped from the layout, which on a one-node graph left it
   * empty and put the modal into its "nothing to show" state.
   */
  domainId: string;
}

/**
 * The domain id a node stands for.
 *
 * Falls back to the vertex id so a node whose properties carry no `id` still
 * renders and is still addressable, rather than disappearing.
 */
export function nodeDomainId(node: GraphNode): string {
  const fromProps = (node.properties as { id?: unknown } | undefined)?.id;
  return typeof fromProps === 'string' && fromProps ? fromProps : node.id;
}

/** Radial 1-hop layout: center = this asset, neighbors on a circle. */
export function layoutGraph(graph: AssetGraph | undefined, assetId: string): PositionedNode[] {
  if (!graph) return [];
  // Compared on the DOMAIN id. The graph keys nodes by vertex id, so comparing the
  // asset id against `node.id` never matched.
  const withDomain = graph.nodes.map((node) => ({ node, domainId: nodeDomainId(node) }));
  const center = withDomain.find((n) => n.domainId === assetId);
  const neighbors = withDomain.filter((n) => n.domainId !== assetId);

  const positioned: PositionedNode[] = [];
  if (center) {
    positioned.push({
      ...center.node,
      domainId: center.domainId,
      x: VIEW_W / 2,
      y: VIEW_H / 2,
      isCenter: true,
    });
  }
  const step = (2 * Math.PI) / Math.max(neighbors.length, 1);
  neighbors.forEach(({ node, domainId }, index) => {
    const angle = index * step - Math.PI / 2;
    positioned.push({
      ...node,
      domainId,
      x: VIEW_W / 2 + RADIUS * Math.cos(angle),
      y: VIEW_H / 2 + RADIUS * Math.sin(angle),
      isCenter: false,
    });
  });
  return positioned;
}
