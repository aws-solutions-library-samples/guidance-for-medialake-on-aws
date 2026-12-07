/**
 * Turning a catalog node into an `AddNodeSpec`, and a proposed change set into an
 * applicable one.
 *
 * The agent names nodes by catalog id and nothing more — that is all it can know
 * from `list_nodes`. `AddNodeSpec` needs the version, title, category and handle
 * lists as well, because `buildNodeConfig` derives the node's handles and display
 * from them; a spec without them yields a node with no handles, which no edge can
 * attach to. So the id is resolved against the catalog here, on the canvas side,
 * where the catalog already is.
 *
 * Edge HANDLE names are resolved here for the same reason. They are per-node data
 * the agent frequently omits or invents, and the store validates an edge against
 * the node's real handles and drops it silently on a miss — nodes appeared, edges
 * did not. The catalog is the only place the true names live, so the guess is made
 * against it rather than against the conventional `output`/`input`, which almost no
 * node actually declares.
 *
 * `specFromCatalogNode` is shared with the `?addNode=` prefill path so a node
 * placed by the agent and a node placed by that param are built identically — they
 * had drifted into two copies of the same mapping.
 */
import { carryHandles } from '../utils/nodeSpec';
import type { AddNodeSpec, CanvasChangeSet } from '../store/workflowStore';
import { areTypesCompatible } from '../utils/connectionValidator';
import { parseDynamicOutputSpec } from '../utils/dynamicOutputs';
import type { ProposedChangeSet, ProposedConnection } from './normaliseChangeSet';

/** The catalog fields a spec is built from (a subset of the palette node type). */
export interface CatalogNodeLike {
  nodeId: string;
  latestVersion: string;
  title: string;
  category: string;
  connections?: {
    inputs?: Array<{
      name: string;
      /** Derived mirror; a catalog row may carry only `kinds` (see handleKinds). */
      types?: string[];
      kinds?: string[];
      shape?: string | null;
      description?: string | null;
      label?: string | null;
      required?: boolean;
      max_connections?: number;
    }> | null;
    outputs?: Array<{
      name: string;
      types?: string[];
      kinds?: string[];
      shape?: string | null;
      description?: string | null;
      label?: string | null;
      output_schema?: unknown;
      outputSchema?: unknown;
    }> | null;
    dynamic_outputs?: unknown;
    dynamicOutputs?: unknown;
  } | null;
}

/** Build the spec the store expects from a catalog entry. */
export function specFromCatalogNode(node: CatalogNodeLike): AddNodeSpec {
  return {
    nodeId: node.nodeId,
    version: node.latestVersion,
    title: node.title,
    category: node.category,
    // Shared carry (utils/nodeSpec): kinds, shape, description and output fields,
    // not just the derived type mirror — an agent-built node must read on the
    // canvas exactly like a hand-dropped one.
    inputs: carryHandles(node.connections?.inputs as never, false),
    outputs: carryHandles(node.connections?.outputs as never, true),
    dynamicOutputs: node.connections?.dynamic_outputs ?? node.connections?.dynamicOutputs,
  };
}

/** One end of a candidate connection, reduced to what pairing needs. */
interface HandleLike {
  name: string;
  types: string[];
}

const outputsOf = (node: CatalogNodeLike): HandleLike[] =>
  (node.connections?.outputs ?? []).map((o) => ({ name: o.name, types: o.types ?? [] }));

const inputsOf = (node: CatalogNodeLike): HandleLike[] =>
  (node.connections?.inputs ?? []).map((i) => ({ name: i.name, types: i.types ?? [] }));

/**
 * A handle carrying only `error` is a failure branch, never the happy path a
 * generated pipeline means.
 *
 * Excluding it first is what makes the most common pairing decidable:
 * `analyze-image` declares `analysis` (`data`) AND `failure` (`error`), and
 * `update-asset-metadata` takes `upstream_result` (`any`) — so both outputs are
 * technically compatible and, without this preference, the edge would be reported
 * ambiguous on the single most ordinary two-node pipeline there is.
 */
const isErrorHandle = (h: HandleLike): boolean =>
  h.types.length > 0 && h.types.every((t) => t === 'error');

/** The one compatible handle, or undefined when the choice is not forced. */
function pickUnique(
  all: HandleLike[],
  compatible: (h: HandleLike) => boolean
): HandleLike | undefined {
  const matches = all.filter(compatible);
  const happy = matches.filter((h) => !isErrorHandle(h));
  if (happy.length === 1) return happy[0];
  return matches.length === 1 ? matches[0] : undefined;
}

/**
 * Whether a name is one the node will grow at runtime from its dynamic-output spec.
 *
 * `conditional-branch` declares no static output per rule — it generates
 * `branch_{rule}` plus a `default`. Those names are legitimate and must not be
 * second-guessed just because they are absent from `connections.outputs`.
 */
function isDynamicOutputName(node: CatalogNodeLike, name: string): boolean {
  const spec = parseDynamicOutputSpec(
    node.connections?.dynamic_outputs ?? node.connections?.dynamicOutputs
  );
  if (!spec) return false;
  if (spec.staticOutputs.includes(name)) return true;
  const prefix = spec.outputTemplate.namePrefix;
  return prefix.length > 0 && name.startsWith(prefix);
}

/**
 * The real handle names for one proposed edge, or null when they cannot be settled.
 *
 * A stated handle is honoured only when the node actually declares it. A name the
 * node does not have is treated as UNSTATED rather than passed through: `output`
 * and `input` are the two the agent invents most often, and passing them through is
 * precisely what produced canvases full of unconnected nodes. Inferring from the
 * node definition is right far more often than a name that is already known wrong.
 *
 * Nothing is invented when the answer is genuinely ambiguous — the edge is reported
 * instead, because a plausible-looking wrong wire is worse than a visible gap.
 */
export function resolveEdgeHandles(
  source: CatalogNodeLike,
  target: CatalogNodeLike,
  edge: ProposedConnection
): { fromHandle: string; toHandle: string } | null {
  const outputs = outputsOf(source);
  const inputs = inputsOf(target);

  const statedOut =
    edge.fromHandle &&
    (outputs.some((o) => o.name === edge.fromHandle) ||
      isDynamicOutputName(source, edge.fromHandle))
      ? edge.fromHandle
      : undefined;
  const statedIn =
    edge.toHandle && inputs.some((i) => i.name === edge.toHandle) ? edge.toHandle : undefined;

  if (statedOut && statedIn) return { fromHandle: statedOut, toHandle: statedIn };

  // A dynamic output has no declared types in the catalog; `any` pairs with all.
  const typesOfOutput = (name: string) => outputs.find((o) => o.name === name)?.types ?? ['any'];

  if (statedOut) {
    const to = pickUnique(inputs, (i) => areTypesCompatible(typesOfOutput(statedOut), i.types));
    return to ? { fromHandle: statedOut, toHandle: to.name } : null;
  }

  if (statedIn) {
    const inTypes = inputs.find((i) => i.name === statedIn)?.types ?? ['any'];
    const from = pickUnique(outputs, (o) => areTypesCompatible(o.types, inTypes));
    return from ? { fromHandle: from.name, toHandle: statedIn } : null;
  }

  // Neither side stated anything usable: only a forced pairing is safe.
  const pairs: Array<{ out: HandleLike; in: HandleLike }> = [];
  for (const out of outputs) {
    for (const inp of inputs) {
      if (areTypesCompatible(out.types, inp.types)) pairs.push({ out, in: inp });
    }
  }
  const happy = pairs.filter((p) => !isErrorHandle(p.out));
  const chosen = happy.length === 1 ? happy[0] : pairs.length === 1 ? pairs[0] : undefined;
  return chosen ? { fromHandle: chosen.out.name, toHandle: chosen.in.name } : null;
}

/** A connection that survived ref resolution but whose handles could not be settled. */
export interface UnresolvedConnection {
  /** Node titles where known, otherwise the agent's own refs. */
  from: string;
  to: string;
}

export interface ResolvedChangeSet {
  changeSet: CanvasChangeSet;
  /** Node ids named by the agent that the catalog does not have. */
  unknownNodeIds: string[];
  /**
   * Connections between two resolved nodes whose handles could not be determined.
   * Reported so the user is told which wires to draw, instead of being handed a
   * canvas that silently lost them.
   */
  unresolvedConnections: UnresolvedConnection[];
}

/**
 * Resolve a proposed change set against the node catalog.
 *
 * Unknown node ids are reported rather than substituted, and their connections are
 * dropped: a pipeline missing a node is visibly incomplete, whereas one silently
 * rewired around the gap looks finished and is wrong. Everything resolvable is
 * still applied — a partial canvas the user can finish beats an empty one.
 */
export function resolveChangeSetSpecs(
  proposed: ProposedChangeSet,
  catalog: readonly CatalogNodeLike[]
): ResolvedChangeSet {
  const byId = new Map(catalog.map((node) => [node.nodeId, node]));
  const unknownNodeIds: string[] = [];
  const catalogByRef = new Map<string, CatalogNodeLike>();

  const addNodes: NonNullable<CanvasChangeSet['addNodes']> = [];
  for (const node of proposed.addNodes) {
    const catalogNode = byId.get(node.nodeId);
    if (!catalogNode) {
      if (!unknownNodeIds.includes(node.nodeId)) unknownNodeIds.push(node.nodeId);
      continue;
    }
    catalogByRef.set(node.ref, catalogNode);
    addNodes.push({
      ref: node.ref,
      spec: specFromCatalogNode(catalogNode),
      ...(node.fieldValues ? { fieldValues: node.fieldValues } : {}),
      ...(node.position ? { position: node.position } : {}),
    });
  }

  const addConnections: NonNullable<CanvasChangeSet['addConnections']> = [];
  const unresolvedConnections: UnresolvedConnection[] = [];
  for (const edge of proposed.addConnections) {
    const source = catalogByRef.get(edge.from);
    const target = catalogByRef.get(edge.to);
    // An endpoint on an unknown node is already reported via unknownNodeIds;
    // repeating it as an unresolved connection would just say the same thing twice.
    if (!source || !target) continue;

    const handles = resolveEdgeHandles(source, target, edge);
    if (!handles) {
      unresolvedConnections.push({ from: source.title || edge.from, to: target.title || edge.to });
      continue;
    }
    addConnections.push({ from: edge.from, to: edge.to, ...handles });
  }

  return { changeSet: { addNodes, addConnections }, unknownNodeIds, unresolvedConnections };
}
