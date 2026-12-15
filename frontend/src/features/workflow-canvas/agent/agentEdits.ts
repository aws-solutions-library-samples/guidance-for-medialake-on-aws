/**
 * Agent edits to the open canvas, as a pure plan.
 *
 * The assistant edits a pipeline the way a person does: add a node, change its settings,
 * connect it, remove what is wrong. `canvas_apply_edits` sends a batch of these; this
 * module turns the batch into the next graph and a result per edit, without touching the
 * store. The store commits the whole batch as ONE undo step (`replaceGraph`), so a turn
 * of agent edits is undone by one Undo.
 *
 * What it does deliberately:
 *
 * - **Edits are independent.** A failed edit is reported and skipped; the rest still
 *   apply. A batch that half-works is more useful than one aborted by its first typo,
 *   and the per-edit results tell the model exactly what to fix.
 * - **Nodes are named loosely, resolved strictly.** An edit can name a node by its id, by
 *   a `ref` it added earlier in the same batch, or by its label. A label must match one
 *   node, case-insensitive; an ambiguous one is an error, never a guess.
 * - **Handles are resolved, not guessed.** A connection may omit a handle; it is then
 *   settled from the two nodes' declared ports (`resolveEdgeHandles`), and only when one
 *   pairing fits. The same rules as a manual connect (`isValidConnection`) then apply.
 */
import type { Edge } from '@xyflow/react';
import type { NodeData } from '../types';
import { buildNodeConfig, computeUniqueNodeLabel, type AddNodeSpec } from '../store/workflowStore';
import { recomputeDynamicOutputs } from '../utils/dynamicOutputs';
import {
  explainConnection,
  isValidConnection,
  type ConnectionRejection,
} from '../utils/connectionValidator';
import { resolveEdgeHandles, specFromCatalogNode, type CatalogNodeLike } from './resolveChangeSet';

/** A canvas node as the store holds it (the fields this module reads and writes). */
export interface CanvasNode {
  id: string;
  type: string;
  position: { x: number; y: number };
  data: NodeData;
  [key: string]: unknown;
}

export type AgentEdit =
  | {
      op: 'add_node';
      /** A name for this node within the batch, so later edits can refer to it. */
      ref?: string;
      /** The catalog node id, e.g. `analyze-image`. */
      nodeId: string;
      version?: string;
      label?: string;
      settings?: Record<string, unknown>;
      position?: { x: number; y: number };
    }
  | {
      op: 'update_node';
      node: string;
      /** Merged into the node's settings; a `null` value removes that setting. */
      settings?: Record<string, unknown>;
      label?: string;
    }
  | { op: 'remove_node'; node: string }
  | { op: 'connect'; from: string; fromHandle?: string; to: string; toHandle?: string }
  | { op: 'disconnect'; edge?: string; from?: string; to?: string }
  | { op: 'set_name'; name: string };

export interface EditResult {
  index: number;
  op: string;
  ok: boolean;
  /** The node or edge the edit created or changed. */
  id?: string;
  error?: string;
}

export interface EditPlan {
  nodes: CanvasNode[];
  edges: Edge[];
  results: EditResult[];
  /** `ref` → the id the node was given, for every node this batch added. */
  refs: Record<string, string>;
  /** The pipeline's new name, when the batch set one. */
  name?: string;
  /** Whether anything in the graph changed. */
  changed: boolean;
}

export interface PlanInput {
  nodes: readonly CanvasNode[];
  edges: readonly Edge[];
  catalog: readonly CatalogNodeLike[];
  edits: readonly AgentEdit[];
}

const COLUMN = 300;
const ROW = 160;

class EditError extends Error {}

/** The next graph and a result per edit. Pure: the inputs are not mutated. */
export function planAgentEdits({ nodes, edges, catalog, edits }: PlanInput): EditPlan {
  let nextNodes: CanvasNode[] = nodes.map((n) => ({ ...n }));
  let nextEdges: Edge[] = edges.map((e) => ({ ...e }));
  const refs: Record<string, string> = {};
  const results: EditResult[] = [];
  const placed = new Set<string>();
  let name: string | undefined;
  let changed = false;

  const catalogById = new Map(catalog.map((c) => [c.nodeId, c]));

  const resolveNode = (key: string): CanvasNode => {
    const k = String(key ?? '').trim();
    if (!k) throw new EditError('no node named');
    const byRef = refs[k];
    const byId = nextNodes.find((n) => n.id === (byRef ?? k));
    if (byId) return byId;
    const byLabel = nextNodes.filter((n) => n.data.label?.toLowerCase() === k.toLowerCase());
    if (byLabel.length === 1) return byLabel[0];
    if (byLabel.length > 1) {
      throw new EditError(`"${k}" names ${byLabel.length} nodes; use the node id`);
    }
    throw new EditError(`no node "${k}" on the canvas`);
  };

  const catalogFor = (node: CanvasNode): CatalogNodeLike | undefined =>
    catalogById.get(node.data.nodeId);

  edits.forEach((edit, index) => {
    const op = String((edit as { op?: unknown })?.op ?? '');
    try {
      switch (edit.op) {
        case 'add_node': {
          const entry = catalogById.get(edit.nodeId);
          if (!entry) throw new EditError(`unknown node type "${edit.nodeId}"`);
          if (edit.version && edit.version !== entry.latestVersion) {
            throw new EditError(
              `only version ${entry.latestVersion} of "${edit.nodeId}" can be added`
            );
          }
          if (edit.ref && refs[edit.ref]) throw new EditError(`ref "${edit.ref}" is used twice`);
          const spec: AddNodeSpec = specFromCatalogNode(entry);
          const config = buildNodeConfig(spec);
          const settings = cleanSettings(edit.settings);
          const id = crypto.randomUUID();
          const label = computeUniqueNodeLabel(
            edit.label?.trim() || config.label,
            nextNodes.map((n) => n.data.label)
          );
          const dynamicOutputs = config.dynamicOutputSpec
            ? recomputeDynamicOutputs(config.dynamicOutputSpec, settings)
            : config.defaultDynamicOutputs;
          nextNodes = [
            ...nextNodes,
            {
              id,
              type: 'aiNode',
              position: edit.position ?? { x: 0, y: 0 },
              data: {
                nodeId: spec.nodeId,
                version: spec.version,
                type: spec.nodeId,
                label,
                config,
                fieldValues: settings,
                status: 'idle',
                dynamicOutputs,
              } as NodeData,
            },
          ];
          if (!edit.position) placed.add(id);
          if (edit.ref) refs[edit.ref] = id;
          results.push({ index, op, ok: true, id });
          changed = true;
          return;
        }
        case 'update_node': {
          const node = resolveNode(edit.node);
          if (!edit.settings && edit.label === undefined) {
            throw new EditError('nothing to change: give settings or a label');
          }
          // A loaded node holds its parameters twice (`configuration` and `fieldValues`)
          // and the serializer spreads `fieldValues` over `configuration`. Both copies get
          // the same values, as the settings panel writes them (design E32): a setting
          // cleared with `null` from `fieldValues` only came back from `configuration` on
          // save.
          const fieldValues: Record<string, unknown> = {
            ...(node.data.configuration ?? {}),
            ...(node.data.fieldValues ?? {}),
          };
          for (const [key, value] of Object.entries(edit.settings ?? {})) {
            if (value === null) delete fieldValues[key];
            else fieldValues[key] = value;
          }
          let label = node.data.label;
          if (edit.label !== undefined) {
            const wanted = edit.label.trim();
            if (!wanted) throw new EditError('a label cannot be empty');
            label = computeUniqueNodeLabel(
              wanted,
              nextNodes.filter((n) => n.id !== node.id).map((n) => n.data.label)
            );
          }
          const spec = node.data.config?.dynamicOutputSpec;
          const dynamicOutputs = spec
            ? recomputeDynamicOutputs(spec, fieldValues)
            : node.data.dynamicOutputs;
          nextNodes = nextNodes.map((n) =>
            n.id === node.id
              ? {
                  ...n,
                  data: {
                    ...n.data,
                    fieldValues,
                    configuration: { ...fieldValues },
                    label,
                    dynamicOutputs,
                  } as NodeData,
                }
              : n
          );
          // A changed branch list can remove a handle an edge was using.
          if (spec) {
            const handles = new Set([
              ...(node.data.config?.outputs ?? []).map((o) => o.id),
              ...(dynamicOutputs ?? []).map((o) => o.id),
            ]);
            nextEdges = nextEdges.filter(
              (e) => e.source !== node.id || !e.sourceHandle || handles.has(e.sourceHandle)
            );
          }
          results.push({ index, op, ok: true, id: node.id });
          changed = true;
          return;
        }
        case 'remove_node': {
          const node = resolveNode(edit.node);
          nextNodes = nextNodes.filter((n) => n.id !== node.id);
          nextEdges = nextEdges.filter((e) => e.source !== node.id && e.target !== node.id);
          for (const [ref, id] of Object.entries(refs)) if (id === node.id) delete refs[ref];
          results.push({ index, op, ok: true, id: node.id });
          changed = true;
          return;
        }
        case 'connect': {
          const source = resolveNode(edit.from);
          const target = resolveNode(edit.to);
          const sourceEntry = catalogFor(source);
          const targetEntry = catalogFor(target);
          if (!sourceEntry || !targetEntry) {
            throw new EditError('a node on this connection is not in the catalog');
          }
          const handles = resolveEdgeHandles(sourceEntry, targetEntry, {
            from: source.id,
            to: target.id,
            fromHandle: edit.fromHandle,
            toHandle: edit.toHandle,
          });
          if (!handles) {
            throw new EditError(
              `could not settle the ports: name fromHandle (${portNames(source, 'out')}) and toHandle (${portNames(target, 'in')})`
            );
          }
          const connection = {
            source: source.id,
            target: target.id,
            sourceHandle: handles.fromHandle,
            targetHandle: handles.toHandle,
          };
          const id = `${source.id}-${handles.fromHandle}-${target.id}-${handles.toHandle}`;
          if (nextEdges.some((e) => e.id === id)) throw new EditError('already connected');
          if (!isValidConnection(connection, nextNodes as never, nextEdges)) {
            const why = explainConnection(connection, nextNodes as never, nextEdges);
            throw new EditError(`connection refused: ${describeRefusal(why)}`);
          }
          nextEdges = [...nextEdges, { id, ...connection }];
          results.push({ index, op, ok: true, id });
          changed = true;
          return;
        }
        case 'disconnect': {
          let matches: Edge[];
          if (edit.edge) {
            matches = nextEdges.filter((e) => e.id === edit.edge);
          } else if (edit.from && edit.to) {
            const source = resolveNode(edit.from);
            const target = resolveNode(edit.to);
            matches = nextEdges.filter((e) => e.source === source.id && e.target === target.id);
          } else {
            throw new EditError('name the edge, or both from and to');
          }
          if (matches.length === 0) throw new EditError('no such connection');
          const gone = new Set(matches.map((e) => e.id));
          nextEdges = nextEdges.filter((e) => !gone.has(e.id));
          results.push({ index, op, ok: true, id: matches.map((e) => e.id).join(',') });
          changed = true;
          return;
        }
        case 'set_name': {
          const wanted = String(edit.name ?? '').trim();
          if (!wanted) throw new EditError('a pipeline name cannot be empty');
          name = wanted.slice(0, 128);
          results.push({ index, op, ok: true });
          return;
        }
        default:
          throw new EditError(
            `unknown op "${op}"; use add_node, update_node, remove_node, connect, disconnect or set_name`
          );
      }
    } catch (error) {
      if (!(error instanceof EditError)) throw error;
      results.push({ index, op, ok: false, error: error.message });
    }
  });

  if (placed.size > 0) nextNodes = autoPlace(nextNodes, nextEdges, placed);

  return { nodes: nextNodes, edges: nextEdges, results, refs, name, changed };
}

/** Drop `null`s from a new node's settings: on add there is nothing to remove. */
function cleanSettings(settings: Record<string, unknown> | undefined): Record<string, unknown> {
  return Object.fromEntries(Object.entries(settings ?? {}).filter(([, v]) => v !== null));
}

function portNames(node: CanvasNode, side: 'in' | 'out'): string {
  const ports =
    side === 'in'
      ? (node.data.config?.inputs ?? []).map((p) => p.id)
      : [
          ...(node.data.config?.outputs ?? []).map((p) => p.id),
          ...(node.data.dynamicOutputs ?? []).map((p) => p.id),
        ];
  return ports.length ? ports.join(', ') : 'none';
}

function describeRefusal(why: ConnectionRejection | null): string {
  switch (why?.kind) {
    case 'self':
      return 'a node cannot connect to itself';
    case 'full':
      return `input "${why.targetLabel}" takes at most ${why.max} connection(s)`;
    case 'type':
      return `input "${why.targetLabel}" takes ${why.expected.join('/')}, the output gives ${why.got.join('/')}`;
    default:
      return 'the ports are not compatible';
  }
}

/**
 * Place the nodes this batch added without a position.
 *
 * A node fed by an already-placed node goes one column to its right, stacked below any
 * sibling already there; anything else starts a new column right of the graph. Rough on
 * purpose: readable without overlap, and the user can tidy with the canvas's own layout.
 */
function autoPlace(nodes: CanvasNode[], edges: Edge[], toPlace: Set<string>): CanvasNode[] {
  const pos = new Map(nodes.filter((n) => !toPlace.has(n.id)).map((n) => [n.id, n.position]));
  const taken = new Set([...pos.values()].map((p) => `${Math.round(p.x)}:${Math.round(p.y)}`));
  const free = (x: number, y: number) => {
    let yy = y;
    while (taken.has(`${Math.round(x)}:${Math.round(yy)}`)) yy += ROW;
    taken.add(`${Math.round(x)}:${Math.round(yy)}`);
    return { x, y: yy };
  };
  const rightEdge = () => Math.max(0, ...[...pos.values()].map((p) => p.x));

  const pending = [...toPlace];
  // Upstream first, so a chain added in one batch flows left to right.
  for (let guard = 0; pending.length > 0 && guard < nodes.length + 1; guard += 1) {
    for (let i = 0; i < pending.length; i += 1) {
      const id = pending[i];
      const upstream = edges.find((e) => e.target === id && pos.has(e.source));
      const waiting = edges.some(
        (e) => e.target === id && toPlace.has(e.source) && !pos.has(e.source)
      );
      if (!upstream && waiting) continue;
      const p = upstream
        ? free(pos.get(upstream.source)!.x + COLUMN, pos.get(upstream.source)!.y)
        : free(pos.size ? rightEdge() + COLUMN : 120, 200);
      pos.set(id, p);
      pending.splice(i, 1);
      i -= 1;
    }
  }
  for (const id of pending) pos.set(id, free(rightEdge() + COLUMN, 200));
  return nodes.map((n) => (toPlace.has(n.id) ? { ...n, position: pos.get(n.id)! } : n));
}
