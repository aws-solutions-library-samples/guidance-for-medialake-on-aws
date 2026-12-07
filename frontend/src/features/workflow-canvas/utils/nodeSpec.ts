/**
 * Catalog node → `AddNodeSpec`, the one shape the store's `addNode` accepts.
 *
 * Built in one place so the palette drag payload, the connection-drop quick-add
 * and the "recently used" strip put identical nodes on the canvas — including
 * the connection data that makes handles visible immediately, and the raw
 * dynamic-output spec that nodes like conditional-branch render from.
 */

import type { NodeSummary, NodeVersion } from '../api/nodeTypes';
import type { AddNodeSpec } from '../store/workflowStore';

export function toAddNodeSpec(node: NodeSummary): AddNodeSpec {
  const spec: AddNodeSpec = {
    nodeId: node.nodeId,
    version: node.latestVersion,
    title: node.title,
    category: node.category,
  };
  if (node.connections) {
    spec.inputs = carryHandles(node.connections.inputs as never, false);
    spec.outputs = carryHandles(node.connections.outputs as never, true);
  }
  return spec;
}

/** The spec for one version of a node, to rebuild a placed step's handles on update. */
export function specFromNodeVersion(version: NodeVersion): AddNodeSpec {
  const conns = version.connections;
  return {
    nodeId: version.nodeId,
    version: version.version,
    title: version.title,
    category: version.category,
    inputs: carryHandles(conns?.inputs as never, false),
    outputs: carryHandles(conns?.outputs as never, true),
    dynamicOutputs:
      conns?.dynamic_outputs ?? (conns as { dynamicOutputs?: unknown } | undefined)?.dynamicOutputs,
  };
}

// Recently used nodes — a short, per-browser list the palette shows first.

export const RECENT_NODES_KEY = 'mlake-canvas-recent-nodes';
export const RECENT_NODES_LIMIT = 8;

export function readRecentNodeIds(): string[] {
  try {
    const raw = localStorage.getItem(RECENT_NODES_KEY);
    const parsed = raw ? (JSON.parse(raw) as unknown) : [];
    return Array.isArray(parsed) ? parsed.filter((x): x is string => typeof x === 'string') : [];
  } catch {
    return [];
  }
}

/** Move `nodeId` to the front; bounded to RECENT_NODES_LIMIT. */
export function recordRecentNode(nodeId: string): string[] {
  const next = [nodeId, ...readRecentNodeIds().filter((id) => id !== nodeId)].slice(
    0,
    RECENT_NODES_LIMIT
  );
  try {
    localStorage.setItem(RECENT_NODES_KEY, JSON.stringify(next));
    // Same-tab listeners (the palette) do not get a `storage` event; tell them.
    window.dispatchEvent(new CustomEvent(RECENT_NODES_KEY));
  } catch {
    // ignore
  }
  return next;
}

/** A catalog handle as the API sends it, in either casing. */
export type RawHandle = {
  name: string;
  types?: string[];
  kinds?: string[];
  shape?: string | null;
  label?: string | null;
  description?: string | null;
  required?: boolean;
  maxConnections?: number;
  max_connections?: number;
  output_schema?: { path: string; type: string; description: string; example?: string | null }[];
  outputSchema?: { path: string; type: string; description: string; example?: string | null }[];
};

/**
 * Catalog handles → the shape `buildNodeConfig` takes, carrying the whole
 * contract (kinds, shape, description, output fields) and not just the derived
 * type mirror.
 *
 * One helper because four call sites need it — palette drag, pipeline load, the
 * agent change-set path and the replay canvas — and a node that reads differently
 * depending on how it reached the canvas is the bug this prevents.
 */
export function carryHandles(handles: RawHandle[] | undefined, isOutput: boolean) {
  return (handles ?? []).map((h) => ({
    name: h.name,
    types: h.types ?? h.kinds ?? ['any'],
    kinds: h.kinds,
    shape: h.shape ?? null,
    description: h.description ?? null,
    label: h.label ?? undefined,
    ...(isOutput ? { outputSchema: h.outputSchema ?? h.output_schema } : {}),
    ...(h.required !== undefined ? { required: h.required } : {}),
    ...((h.maxConnections ?? h.max_connections) !== undefined
      ? { max_connections: h.maxConnections ?? h.max_connections }
      : {}),
  }));
}

/**
 * Add any handle a recorded edge names but `handles` lacks, so the edge has
 * something to attach to.
 *
 * Replay draws a run from its as-ran snapshot, but a node's handles come from
 * the CURRENT catalog. When the catalog has not got the node, did not load, or
 * the as-ran version named a handle differently, the recorded edge pointed at a
 * handle that did not exist and React Flow silently dropped it — the replay
 * showed the nodes unconnected. The edges are the record of what was wired, so
 * they are allowed to supply what the catalog cannot. Added handles accept
 * anything: the run already happened, so there is nothing to validate.
 */
export function withEdgeHandles<H extends { name: string }>(
  handles: H[],
  names: Iterable<string | null | undefined>,
  isOutput: boolean
): (H | ReturnType<typeof carryHandles>[number])[] {
  const have = new Set(handles.map((h) => h.name));
  const missing = [...new Set([...names].filter((x): x is string => !!x && !have.has(x)))];
  if (missing.length === 0) return handles;
  return [
    ...handles,
    ...carryHandles(
      missing.map((name) => ({ name, types: ['any'] })),
      isOutput
    ),
  ];
}
