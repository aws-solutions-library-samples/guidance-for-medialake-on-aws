/**
 * Pre-save graph connectivity rule (canvas NF1).
 *
 * A node with no inbound or outbound edge is normally an authoring mistake and
 * Save refuses it. The ONE deliberate exception is a node referenced as a
 * `map-items` processor: the compiled Map chain feeds it one immutable chunk
 * per iteration, so it carries no edge by design. Before
 * this exception existed, Save was a dead end on every map pipeline — the
 * disconnected-nodes toast fired and nothing was ever persisted (found live).
 *
 * Pure so both the canvas and its tests apply exactly the same rule.
 */

export interface ConnectivityNode {
  id: string;
  data?: {
    nodeType?: string;
    configuration?: Record<string, unknown> | undefined;
  };
}

export interface ConnectivityEdge {
  source: string;
  target: string;
}

/**
 * The instance id a map node runs per chunk, from either key style.
 *
 * The stored pipeline is read back in `snake_case` (`GET /pipelines/{id}`)
 * while the as-ran execution snapshot comes through the camelCase API envelope
 * (`GET /executions/{id}/snapshot`) — same field, two spellings, per the
 * repo's snake_case-domain / camelCase-JSON split. Reading only one spelling is
 * why the derived processor link rendered in the editor but silently vanished
 * in Replay (found live).
 */
function processorInstanceId(node: ConnectivityNode): string | undefined {
  if (node.data?.nodeType !== 'map-items') return undefined;
  const processor = node.data?.configuration?.processor as
    { node_instance_id?: string; nodeInstanceId?: string } | undefined;
  return processor?.node_instance_id ?? processor?.nodeInstanceId;
}

/** Instance ids referenced as a map-items processor (edge-exempt). */
export function mapProcessorInstanceIds(nodes: ConnectivityNode[]): Set<string> {
  const ids = new Set<string>();
  for (const node of nodes) {
    const target = processorInstanceId(node);
    if (target) ids.add(target);
  }
  return ids;
}

/**
 * Nodes that are genuinely disconnected — every node with no edge, minus the
 * map processors that are exempt by design. A single-node graph is never
 * disconnected.
 */
export function findDisconnectedNodes(
  nodes: ConnectivityNode[],
  edges: ConnectivityEdge[]
): ConnectivityNode[] {
  if (nodes.length <= 1) return [];
  const connected = new Set<string>();
  for (const edge of edges) {
    connected.add(edge.source);
    connected.add(edge.target);
  }
  const exempt = mapProcessorInstanceIds(nodes);
  return nodes.filter((n) => !connected.has(n.id) && !exempt.has(n.id));
}

/** Prefix marking an edge as DERIVED — never persisted, never user-editable. */
export const MAP_PROCESSOR_EDGE_PREFIX = 'map-processor:';

export interface DerivedProcessorEdge {
  id: string;
  source: string;
  target: string;
  /**
   * A BUILT-IN edge type: the canvas' custom default edge renders a delete
   * affordance and ignores `label`, neither of which suits a derived link.
   */
  type: 'smoothstep';
  label: string;
  animated: false;
  deletable: false;
  selectable: false;
  focusable: false;
  /** Marks the edge as derived so serialization can filter it out defensively. */
  data: { derived: true };
  style: { strokeDasharray: string; stroke: string; strokeWidth: number };
  labelStyle: { fill: string; fontSize: number };
  labelBgStyle: { fill: string };
}

/**
 * Derived edges from each map-items node to the node it runs per chunk.
 *
 * The processor is edgeless in the real graph BY DESIGN, which reads on canvas
 * as a node someone forgot to wire — it is exactly why two separate validators
 * (the backend's required-input check and the canvas' pre-save connectivity
 * check) both rejected valid map pipelines. Drawing the relationship makes the
 * intent legible without inventing a real edge: these are generated at render
 * time from the map node's own configuration, are not selectable or deletable,
 * and are never part of the stored graph.
 *
 * `labelFor` lets Replay name the ACTUAL fan-out ("×5 chunks") where the
 * editor can only state the intent ("Runs per chunk") — the count is a recorded
 * fact, so it is passed in rather than guessed here.
 */
export function mapProcessorEdges(
  nodes: ConnectivityNode[],
  label: string,
  labelFor?: (mapNodeId: string) => string | undefined
): DerivedProcessorEdge[] {
  const ids = new Set(nodes.map((n) => n.id));
  const edges: DerivedProcessorEdge[] = [];
  for (const node of nodes) {
    const target = processorInstanceId(node);
    // A dangling reference draws nothing — the form and the deploy report it.
    if (!target || !ids.has(target)) continue;
    edges.push({
      id: `${MAP_PROCESSOR_EDGE_PREFIX}${node.id}->${target}`,
      source: node.id,
      target,
      type: 'smoothstep',
      label: labelFor?.(node.id) ?? label,
      animated: false,
      deletable: false,
      selectable: false,
      focusable: false,
      data: { derived: true },
      style: {
        strokeDasharray: '4 4',
        stroke: 'var(--color-text-secondary)',
        strokeWidth: 1.5,
      },
      labelStyle: { fill: 'var(--color-text-secondary)', fontSize: 10 },
      labelBgStyle: { fill: 'var(--surface-bg)' },
    });
  }
  return edges;
}
