/**
 * Reading a proposed change set out of the agent's `apply_canvas_change_set`
 * payload.
 *
 * The registry declares `{addNodes, addConnections}` — the store's own
 * `CanvasChangeSet` — and that is the contract. This normaliser exists because the
 * agent does not reliably honour it: asked to build a pipeline it has emitted
 * `{"operation":"create_pipeline","pipeline":{"nodes":[…]}}`, which carried a
 * perfectly good pipeline that nothing could apply. Rejecting it would be defensible
 * and useless — the user's pipeline is right there in the payload.
 *
 * So both shapes are accepted, converging on the canonical one. What is NOT
 * tolerated is a node without an identifiable node id: without it there is nothing
 * to resolve against the catalog, and inventing one would place a node the user
 * never asked for.
 *
 * The node SPEC is deliberately not built here. `AddNodeSpec` needs the version,
 * title, category and handle lists that only the node catalog knows, and the agent
 * knows none of them — it knows node ids. Resolution happens on the canvas, where
 * the catalog lives (see `resolveChangeSetSpecs`).
 */

/** A node in a proposed change set, before catalog resolution. */
export interface ProposedNode {
  /** Caller-local id, unique within the change set, referenced by connections. */
  ref: string;
  /** Catalog node id (e.g. `agent_trigger`). */
  nodeId: string;
  /** Parameter values for the node, applied as-is. */
  fieldValues?: Record<string, unknown>;
  position?: { x: number; y: number };
}

/** A connection in a proposed change set, in node refs. */
export interface ProposedConnection {
  from: string;
  /**
   * The source node's output handle name, when the payload actually named one.
   * Absent means "not stated" — it is resolved against the node's definition on
   * the canvas, not guessed here.
   */
  fromHandle?: string;
  to: string;
  /** The target node's input handle name, same contract as `fromHandle`. */
  toHandle?: string;
}

export interface ProposedChangeSet {
  addNodes: ProposedNode[];
  addConnections: ProposedConnection[];
}

const asRecord = (value: unknown): Record<string, unknown> | null =>
  value && typeof value === 'object' && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null;

const asArray = (value: unknown): unknown[] => (Array.isArray(value) ? value : []);

const asString = (value: unknown): string =>
  typeof value === 'string' && value.length > 0 ? value : '';

/**
 * The node id a proposed node names, under any of the spellings seen in practice.
 *
 * `spec.nodeId` is the canonical form. `nodeId` bare and `type` both appear in the
 * `create_pipeline` shape the agent emits.
 */
function readNodeId(node: Record<string, unknown>): string {
  const spec = asRecord(node.spec);
  return (
    asString(spec?.nodeId) || asString(node.nodeId) || asString(node.node_id) || asString(node.type)
  );
}

/**
 * The ref a proposed node is known by within the change set.
 *
 * `instanceId` is what the agent actually emits, and its connections reference
 * those values. `ref` is the canonical name; `id` appears in some variants. Falls
 * back to a positional ref so a change set with no ids at all still connects in
 * order.
 */
function readRef(node: Record<string, unknown>, index: number): string {
  return (
    asString(node.ref) ||
    asString(node.instanceId) ||
    asString(node.instance_id) ||
    asString(node.id) ||
    `n${index}`
  );
}

function readPosition(node: Record<string, unknown>): { x: number; y: number } | undefined {
  const position = asRecord(node.position);
  if (!position) return undefined;
  const { x, y } = position;
  return typeof x === 'number' && typeof y === 'number' ? { x, y } : undefined;
}

function readFieldValues(node: Record<string, unknown>): Record<string, unknown> | undefined {
  // `config` is what the agent emits; `parameters` appears in another variant.
  return (
    asRecord(node.fieldValues) ?? asRecord(node.config) ?? asRecord(node.parameters) ?? undefined
  );
}

/** Key comparison that ignores case and separators: `source_node_id` → `sourcenodeid`. */
const normaliseKey = (key: string): string => key.toLowerCase().replace(/[^a-z]/g, '');

const SOURCE_PREFIXES = ['from', 'source'];
const TARGET_PREFIXES = ['to', 'target'];

/**
 * An edge endpoint, matched by the shape of the key rather than an exact name.
 *
 * The agent used `sourceNodeInstanceId` and `sourceNodeId` on consecutive runs for
 * the same thing, so an allowlist of spellings loses: each new one silently drops
 * every edge, which is how a pipeline arrived with three nodes and no connections.
 * Any key reading as a source/target node reference is accepted, and handle keys are
 * excluded so `sourceHandle` is never mistaken for the node it belongs to.
 */
function readEndpoint(edge: Record<string, unknown>, side: 'source' | 'target'): string {
  const prefixes = side === 'source' ? SOURCE_PREFIXES : TARGET_PREFIXES;
  for (const [key, value] of Object.entries(edge)) {
    const normalised = normaliseKey(key);
    if (normalised.includes('handle')) continue;
    if (!prefixes.some((prefix) => normalised.startsWith(prefix))) continue;
    const candidate = asString(value);
    if (candidate) return candidate;
  }
  return '';
}

/** The handle name on one side of an edge, matched the same way. */
function readHandle(edge: Record<string, unknown>, side: 'source' | 'target'): string {
  const prefixes = side === 'source' ? SOURCE_PREFIXES : TARGET_PREFIXES;
  for (const [key, value] of Object.entries(edge)) {
    const normalised = normaliseKey(key);
    if (!normalised.includes('handle')) continue;
    if (!prefixes.some((prefix) => normalised.startsWith(prefix))) continue;
    const candidate = asString(value);
    if (candidate) return candidate;
  }
  return '';
}

/**
 * One connection, from any of the spellings seen in practice.
 *
 * Handle names are passed through exactly as given, or left ABSENT when the payload
 * does not state them. They used to be defaulted to `output`/`input`, which was
 * wrong far more often than it was right: of the 132 shipped node types only 8
 * declare an output named `output` and only 18 of the 122 with inputs declare one
 * named `input`. Real names are `trigger`, `image`, `analysis`, `upstream_result`.
 * Since the store validates an edge against the node's actual handles and rejects
 * it silently on a miss, that default turned every handle-less payload into a
 * canvas full of unconnected nodes. Resolving an absent handle needs the node
 * catalog, so it happens in `resolveChangeSetSpecs`, not here.
 */
function readConnection(raw: unknown): ProposedConnection | null {
  const edge = asRecord(raw);
  if (!edge) return null;
  const from = readEndpoint(edge, 'source');
  const to = readEndpoint(edge, 'target');
  if (!from || !to) return null;
  const fromHandle = readHandle(edge, 'source');
  const toHandle = readHandle(edge, 'target');
  return {
    from,
    to,
    ...(fromHandle ? { fromHandle } : {}),
    ...(toHandle ? { toHandle } : {}),
  };
}

/**
 * Read a change set from an action payload, or null when there is nothing to build.
 *
 * Never throws: this runs on model output.
 */
export function normaliseChangeSetPayload(payload: unknown): ProposedChangeSet | null {
  const root = asRecord(payload);
  if (!root) return null;

  // Canonical shape first, then the `create_pipeline` wrapper — which puts the
  // nodes at the ROOT and keeps only name/description/tags under `pipeline`.
  const pipeline = asRecord(root.pipeline);
  const nodeCandidates = [root.addNodes, root.nodes, pipeline?.nodes];
  const rawNodes = nodeCandidates.map(asArray).find((list) => list.length > 0) ?? [];
  const connectionCandidates = [
    root.addConnections,
    root.connections,
    root.edges,
    pipeline?.connections,
    pipeline?.edges,
  ];
  const rawConnections = connectionCandidates.map(asArray).find((list) => list.length > 0) ?? [];

  const addNodes: ProposedNode[] = [];
  rawNodes.forEach((raw, index) => {
    const node = asRecord(raw);
    if (!node) return;
    const nodeId = readNodeId(node);
    // A node with no identifiable catalog id cannot be resolved, and guessing
    // would place something the user never approved.
    if (!nodeId) return;
    addNodes.push({
      ref: readRef(node, index),
      nodeId,
      ...(readFieldValues(node) ? { fieldValues: readFieldValues(node) } : {}),
      ...(readPosition(node) ? { position: readPosition(node) } : {}),
    });
  });

  if (addNodes.length === 0) return null;

  const refs = new Set(addNodes.map((n) => n.ref));
  const addConnections = rawConnections
    .map(readConnection)
    .filter((edge): edge is ProposedConnection => edge !== null)
    // An edge naming a node outside this change set has nothing to attach to.
    .filter((edge) => refs.has(edge.from) && refs.has(edge.to));

  return { addNodes, addConnections };
}
