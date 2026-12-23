/**
 * Workflow Store - Zustand State Management
 *
 * Manages workflow canvas state including nodes, edges, and deployment status.
 * Follows the actions namespace pattern for consistent state management.
 */

import { create } from 'zustand';
import { subscribeWithSelector } from 'zustand/middleware';
import type { Edge, Connection } from '@xyflow/react';
import type {
  NodeData,
  WorkflowMetadata,
  WorkflowVersion,
  HandleConfig,
  HandleType,
} from '../types';
import type { NodeConfig } from '../types';
import type { DeploymentStatusValue } from './deploymentSlice';
import { recomputeDynamicOutputs, parseDynamicOutputSpec } from '../utils/dynamicOutputs';
import { isValidConnection } from '../utils/connectionValidator';
import type { DynamicOutputSpec } from '../utils/dynamicOutputs';
import { effectiveAlias, rewriteReferences } from '../utils/reAlias';
import { ensureUniqueAlias, generateAlias } from '../services/pipelineSerializer';
import { JOIN_POLICY_KEY, ON_FAILURE_KEY } from '../utils/joinPolicy';
import { STATE_DOCUMENTS_KEY } from '../utils/nodeState';
import type { PanelCommitPlan } from '../components/node-panel/panelCommit';

// Custom node type that works with our NodeData
interface WorkflowNode {
  id: string;
  type: string;
  position: { x: number; y: number };
  data: NodeData;
}

/**
 * Compute a deterministic hash string from the current nodes and edges.
 * Used for dirty-state tracking — comparing the current state to the last saved snapshot.
 */
function computeStateHash(nodes: WorkflowNode[], edges: Edge[]): string {
  const data = {
    nodes: nodes.map((n) => ({ id: n.id, position: n.position, data: n.data })),
    edges: edges.map((e) => ({
      id: e.id,
      source: e.source,
      target: e.target,
      sourceHandle: e.sourceHandle,
      targetHandle: e.targetHandle,
    })),
  };
  return JSON.stringify(data);
}

/**
 * Payload for adding a new node to the canvas from the palette.
 *
 * ``nodeId`` and ``version`` are required — they identify the node
 * definition in the catalog and must be set from the actual palette data,
 * never generated (no UUID fallback).
 */
export interface AddNodeSpec {
  nodeId: string;
  version: string;
  title: string;
  category: string;
  /** Connection definitions from the palette catalog. */
  inputs?: Array<{
    name: string;
    types: string[];
    kinds?: string[];
    shape?: string | null;
    description?: string | null;
    label?: string;
    required?: boolean;
    max_connections?: number;
  }>;
  outputs?: Array<{
    name: string;
    types: string[];
    kinds?: string[];
    shape?: string | null;
    description?: string | null;
    outputSchema?: { path: string; type: string; description: string; example?: string | null }[];
    label?: string;
  }>;
  /**
   * Raw dynamic-output spec forwarded from the palette catalog
   * (`connections.dynamic_outputs`). Parsed via parseDynamicOutputSpec on drop
   * so the node knows to recompute per-item output handles (e.g. one handle per
   * conditional-branch rule). Casing-agnostic; may be snake_case from the API.
   */
  dynamicOutputs?: unknown;
}

/**
 * A canvas change set the interface agent emits (apply_canvas_change_set).
 *
 * Nodes carry a caller-assigned ``ref`` (a local string like "n1") instead of
 * an instance id — the store generates the real UUID on add and resolves the
 * refs to those UUIDs when creating connections. This lets a single change set
 * add nodes AND connect them without the agent knowing the generated ids.
 * Small change sets (one node) are incremental; a full change set builds a
 * whole pipeline at once — same action either way.
 */
export interface CanvasChangeSet {
  addNodes?: Array<{
    /** Caller-local id, unique within this change set (e.g. "n1"). */
    ref: string;
    spec: AddNodeSpec;
    /** Node parameter values, validated against the catalog config schema. */
    fieldValues?: Record<string, unknown>;
    position?: { x: number; y: number };
  }>;
  addConnections?: Array<{
    /** Source node ref (from addNodes) and its output handle name. */
    from: string;
    fromHandle: string;
    /** Target node ref and its input handle name. */
    to: string;
    toHandle: string;
  }>;
}

/**
 * Maps a manifest types array to the most specific HandleType for coloring.
 * Returns the first non-'any' type, or 'any' if all types are 'any'.
 *
 * For media subtypes (image, video, audio), prefers the specific subtype
 * over 'media' when both are present.
 */
export function mapPrimaryType(types: string[]): HandleType {
  if (!types || types.length === 0) return 'any';
  const specific = types.find((t) => t !== 'any');
  return (specific as HandleType) || 'any';
}

/**
 * Build a node's display/handle `config` (NodeConfig) from a catalog spec.
 *
 * Shared by the palette-drop path (addNode) and the pipeline-load enrichment.
 * Saving a pipeline drops this catalog-derived schema (it's re-derivable), so
 * on load each deserialized node must be re-enriched with it — without
 * `data.config`, AINode throws on `config.fields`. `fields`/`color`/`icon` are
 * placeholders; the full field definitions load from the catalog
 * (`useNodeVersion`) when the user opens node settings.
 */
export function buildNodeConfig(spec: AddNodeSpec): NodeConfig {
  const inputs: HandleConfig[] = (spec.inputs || []).map((inp) => ({
    id: inp.name,
    type: mapPrimaryType(inp.types),
    label: inp.label || inp.name,
    dataTypes: inp.types,
    kinds: inp.kinds,
    shape: inp.shape ?? null,
    description: inp.description ?? null,
    required: inp.required ?? true,
    maxConnections: inp.max_connections ?? -1,
  }));

  const outputs: HandleConfig[] = (spec.outputs || []).map((out) => ({
    id: out.name,
    type: mapPrimaryType(out.types),
    label: out.label || out.name,
    dataTypes: out.types,
    kinds: out.kinds,
    shape: out.shape ?? null,
    description: out.description ?? null,
    outputSchema: out.outputSchema,
  }));

  const dynamicOutputSpec = parseDynamicOutputSpec(spec.dynamicOutputs);

  return {
    type: spec.nodeId,
    label: spec.title || spec.nodeId,
    // Palette category string comes from the backend (9 backend categories)
    // and may not match the local NodeCategory union. It's only used for
    // display in AINode — safe to cast.
    category: spec.category as NodeConfig['category'],
    color: '#6366f1',
    icon: 'box',
    description: '',
    fields: [],
    inputs,
    outputs,
    dynamicOutputs: !!dynamicOutputSpec?.enabled,
    dynamicOutputSpec,
    defaultDynamicOutputs: undefined,
  };
}

/**
 * Compute a unique, human-friendly display label for a newly added node.
 * The first instance keeps the base name; subsequent duplicates get a
 * parenthesized counter — e.g. "Send Email", "Send Email (2)", "Send Email (3)".
 *
 * Numbering is based on the labels already on the canvas, so renaming or
 * removing nodes doesn't leave gaps that break identification.
 */
export function computeUniqueNodeLabel(baseName: string, existingLabels: string[]): string {
  const used = new Set(existingLabels);
  if (!used.has(baseName)) return baseName;
  let counter = 2;
  while (used.has(`${baseName} (${counter})`)) counter++;
  return `${baseName} (${counter})`;
}

/** One undoable state of the graph. Selection is not part of it. */
export interface GraphSnapshot {
  nodes: WorkflowNode[];
  edges: Edge[];
}

/** Undo depth. Deep enough for a long editing session, bounded so a graph of
 *  hundreds of nodes edited for an hour does not hold hundreds of copies. */
export const HISTORY_LIMIT = 50;

interface WorkflowState {
  nodes: WorkflowNode[];
  edges: Edge[];
  selectedNodeIds: string[];
  metadata: WorkflowMetadata;
  /** JSON hash of the last saved state, or null if never saved */
  lastSavedSnapshot: string | null;
  /** Whether the current canvas state differs from the last saved snapshot */
  isDirty: boolean;
  /** Undo stack — snapshots taken BEFORE each user-intent mutation. */
  past: GraphSnapshot[];
  /** Redo stack — cleared by any new mutation. */
  future: GraphSnapshot[];
}

interface WorkflowActions {
  addNode: (spec: AddNodeSpec, position: { x: number; y: number }) => void;
  /**
   * Apply a whole change set atomically (interface-agent canvas building):
   * add nodes (ref→UUID), connect them by ref+handle, and set fieldValues.
   * Returns the count applied so the caller can report/toast.
   */
  applyChangeSet: (changeSet: CanvasChangeSet) => {
    nodesAdded: number;
    edgesAdded: number;
    edgesRejected: number;
  };
  /**
   * Replace the whole graph as ONE undo step: a batch of assistant edits
   * (`agent/agentEdits.ts`) lands, and is undone, as one change.
   */
  replaceGraph: (nodes: WorkflowNode[], edges: Edge[]) => void;
  removeNodes: (nodeIds: string[]) => void;
  /**
   * Delete every member of one placed block, and every edge touching them, as ONE
   * undo step. The block is a view over its members; deleting it means deleting
   * them — including the internal edges a collapsed block does not draw.
   */
  removeBlock: (blockInstanceId: string) => void;
  /**
   * Dissolve a block but keep its nodes: clear the block provenance from every
   * member, as ONE undo step. The nodes, edges and configuration are untouched.
   */
  ungroupBlock: (blockInstanceId: string) => void;
  /**
   * Merge `data` into several nodes as ONE undo step — applying a block preset
   * touches every member, and undoing it should not take one press per node.
   */
  updateNodesData: (updates: { id: string; data: Partial<NodeData> }[]) => void;
  /** Add several edges as ONE undo step (connecting a dropped block's Needs). */
  addEdges: (edges: Edge[]) => void;
  /**
   * Add already-materialised nodes and edges (paste / duplicate) in ONE
   * checkpointed mutation, and select them so the next action targets the copy.
   */
  addSubgraph: (nodes: WorkflowNode[], edges: Edge[]) => void;
  updateNodeData: (nodeId: string, data: Partial<NodeData>) => void;
  /**
   * Apply a node settings panel Save as ONE undo step: the edited step's parameter
   * changes, step settings, pins, name and lineage; the reference rewrites a rename
   * implies in every other node; a staged version on every step of the type; and the
   * edges the plan removes. Dynamic outputs and handles are reconciled for every
   * touched node in the same mutation.
   */
  applyPanelCommit: (plan: PanelCommitPlan) => void;
  updateNodePosition: (nodeId: string, position: { x: number; y: number }) => void;
  setNodes: (nodes: WorkflowNode[]) => void;
  /**
   * Replace the node array for an IN-FLIGHT drag frame: positions move, but the
   * graph is not re-serialized and `isDirty` is left for the drag-end commit
   * (`setNodes`) to settle. React Flow emits one position change per pointer
   * frame; hashing every node and edge on each of them is O(graph) work for a
   * boolean nobody reads until the pointer is released.
   */
  setNodesInFlight: (nodes: WorkflowNode[]) => void;
  addEdge: (edge: Edge) => void;
  removeEdge: (edgeId: string) => void;
  setEdges: (edges: Edge[]) => void;
  setSelectedNodes: (nodeIds: string[]) => void;
  saveWorkflow: () => void;
  setWorkflowName: (name: string) => void;
  /** Team scope: a team id, or null for tenant scope. */
  setWorkflowTeamId: (teamId: string | null) => void;
  /** Run-as: a user or team, or null for the pipeline itself. */
  setWorkflowRunAs: (runAs: { kind: 'user' | 'team'; id: string } | null) => void;
  setDeploymentStatus: (status: DeploymentStatusValue) => void;
  /**
   * Seed the current version number + deployment status from a loaded pipeline
   * record (edit mode). Without this a saved/deployed pipeline opens showing the
   * store's default "V1 / DRAFT" regardless of its real version and status.
   */
  hydrateVersion: (
    version: number,
    status: DeploymentStatusValue,
    deployedVersion?: number | null
  ) => void;
  resetWorkflow: () => void;
  /** Capture current state hash as saved snapshot and set isDirty to false */
  markSaved: () => void;
  /**
   * Record the current graph as an undo point. Called BEFORE a mutation the
   * user meant (add, delete, connect, disconnect, edit, paste, tidy, drag).
   * React Flow's own change stream (select, dimensions, in-flight positions)
   * must NOT checkpoint — a drag is one intent, not sixty.
   */
  checkpoint: () => void;
  undo: () => void;
  redo: () => void;
  /** Drop both stacks — on load of a different pipeline, or reset. */
  clearHistory: () => void;
}

// Internal store type
type WorkflowStore = WorkflowState & { actions: WorkflowActions };

const createInitialVersion = (): WorkflowVersion => ({
  version: 1,
  versionLabel: 'V1',
  createdAt: new Date(),
  createdBy: 'current-user',
  deploymentStatus: 'DRAFT',
  isLatest: true,
});

const createInitialMetadata = (): WorkflowMetadata => {
  const initialVersion = createInitialVersion();
  return {
    id: crypto.randomUUID(),
    name: 'Untitled Workflow',
    description: '',
    currentVersion: initialVersion,
    versionHistory: [initialVersion],
  };
};

const initialState: WorkflowState = {
  nodes: [],
  edges: [],
  selectedNodeIds: [],
  metadata: createInitialMetadata(),
  lastSavedSnapshot: null,
  isDirty: false,
  past: [],
  future: [],
};

/** Strip transient React Flow flags so a restored snapshot is not pre-selected/dragging. */
function snapshotOf(nodes: WorkflowNode[], edges: Edge[]): GraphSnapshot {
  return {
    nodes: nodes.map((n) => {
      const copy = { ...n } as WorkflowNode & { selected?: boolean; dragging?: boolean };
      delete copy.selected;
      delete copy.dragging;
      return copy as WorkflowNode;
    }),
    edges: edges.map((e) => {
      const copy = { ...e };
      delete copy.selected;
      return copy;
    }),
  };
}

/**
 * Recompute one node's dynamic output handles from its values, and drop the edges that
 * leave a handle which no longer exists.
 *
 * A node like Conditional branch emits one output per rule; editing a rule changes the
 * handle set, so an edge on a removed rule's handle must go in the same mutation. Shared
 * by `updateNodeData` and `applyPanelCommit` so the two cannot drift.
 */
export function reconcileDynamicOutputs(
  node: WorkflowNode,
  edges: Edge[]
): { node: WorkflowNode; edges: Edge[] } {
  const config = node.data.config;
  const spec = config?.dynamicOutputSpec as DynamicOutputSpec | undefined;
  if (!config?.dynamicOutputs || !spec?.enabled) return { node, edges };

  const previous = node.data.dynamicOutputs ?? [];
  const next = recomputeDynamicOutputs(spec, node.data.fieldValues ?? {});
  const nextIds = new Set(next.map((o) => o.id));
  const deleted = new Set(previous.map((o) => o.id).filter((id) => !nextIds.has(id)));
  const keptEdges =
    deleted.size === 0
      ? edges
      : edges.filter(
          (edge) =>
            !(
              edge.source === node.id &&
              edge.sourceHandle != null &&
              deleted.has(edge.sourceHandle)
            )
        );
  return {
    node: { ...node, data: { ...node.data, dynamicOutputs: next } } as WorkflowNode,
    edges: keptEdges,
  };
}

/**
 * Drop the edges whose handle a node no longer has: after its handle config was rebuilt
 * from another node version, a removed static port or input takes its edges with it.
 */
function dropEdgesOnMissingHandles(node: WorkflowNode, edges: Edge[]): Edge[] {
  const config = node.data.config;
  if (!config) return edges;
  const outputs = new Set([
    ...(config.outputs ?? []).map((h) => h.id),
    ...(node.data.dynamicOutputs ?? []).map((o) => o.id),
  ]);
  const inputs = new Set((config.inputs ?? []).map((h) => h.id));
  return edges.filter((edge) => {
    if (edge.source === node.id && edge.sourceHandle != null && !outputs.has(edge.sourceHandle)) {
      return false;
    }
    if (edge.target === node.id && edge.targetHandle != null && !inputs.has(edge.targetHandle)) {
      return false;
    }
    return true;
  });
}

function withoutKeys(values: Record<string, unknown> | undefined, keys: readonly string[]) {
  const next = { ...(values ?? {}) };
  for (const key of keys) delete next[key];
  return next;
}

/** The `past` stack with the current graph pushed, bounded to HISTORY_LIMIT. */
function pushPast(state: WorkflowState): GraphSnapshot[] {
  const snap = snapshotOf(state.nodes, state.edges);
  const last = state.past[state.past.length - 1];
  // A checkpoint that changes nothing (double-click, drag of zero pixels) is
  // not an undo step; undo would otherwise appear to do nothing once.
  if (
    last &&
    computeStateHash(last.nodes, last.edges) === computeStateHash(snap.nodes, snap.edges)
  ) {
    return state.past;
  }
  const next = [...state.past, snap];
  return next.length > HISTORY_LIMIT ? next.slice(next.length - HISTORY_LIMIT) : next;
}

/**
 * Internal Zustand store - not exported directly
 */
const useWorkflowStoreInternal = create<WorkflowStore>()(
  subscribeWithSelector((set, get) => ({
    ...initialState,

    // Actions namespace
    actions: {
      addNode: (spec: AddNodeSpec, position: { x: number; y: number }) => {
        if (!spec.nodeId || !spec.version) {
          // Fail fast — never silently invent an ID/version. A drop without
          // a real nodeId/version would yield a 404 on settings fetch.
          throw new Error(
            `[workflowStore] addNode requires nodeId and version; got ${JSON.stringify(spec)}`
          );
        }

        // Display/handle config from the catalog spec. Shared with the
        // pipeline-load enrichment so dropped and loaded nodes are identical.
        const config = buildNodeConfig(spec);

        const newNode: WorkflowNode = {
          // React Flow instance id — a UUID so the same node definition can
          // be dropped on the canvas multiple times.
          id: crypto.randomUUID(),
          type: 'aiNode',
          position,
          data: {
            nodeId: spec.nodeId,
            version: spec.version,
            type: spec.nodeId,
            label: config.label,
            config,
            fieldValues: {},
            status: 'idle',
            dynamicOutputs: config.defaultDynamicOutputs,
          },
        };

        set((state) => {
          const past = pushPast(state);
          // Give the instance a unique, human-friendly display name: the first
          // instance keeps the base name, duplicates get " (2)", " (3)", …
          const uniqueLabel = computeUniqueNodeLabel(
            config.label,
            state.nodes.map((n) => n.data.label)
          );
          // The Reference name is fixed at placement, so a later Step name edit can
          // never change what other steps reference it by.
          const alias = ensureUniqueAlias(
            generateAlias(uniqueLabel),
            state.nodes.map((n) => effectiveAlias(n.data))
          );
          const nodeWithLabel: WorkflowNode = {
            ...newNode,
            data: { ...newNode.data, label: uniqueLabel, alias },
          };
          const newNodes = [...state.nodes, nodeWithLabel];
          const hash = computeStateHash(newNodes, state.edges);
          return {
            past,
            future: [],

            nodes: newNodes,
            isDirty: hash !== state.lastSavedSnapshot,
          };
        });
      },

      applyChangeSet: (changeSet: CanvasChangeSet) => {
        const addNodes = changeSet.addNodes ?? [];
        const addConnections = changeSet.addConnections ?? [];

        // Resolve caller refs → generated instance UUIDs as we build the nodes.
        const refToId = new Map<string, string>();
        const builtNodes: WorkflowNode[] = [];
        // Auto-lay out nodes the agent didn't position: a simple left→right
        // column so a generated pipeline is readable without overlap.
        let autoX = 120;

        for (const item of addNodes) {
          if (!item.spec?.nodeId || !item.spec?.version) {
            // Skip malformed entries rather than throw — a partial change set
            // is more useful than an aborted one; the count reflects reality.
            continue;
          }
          const config = buildNodeConfig(item.spec);
          const id = crypto.randomUUID();
          refToId.set(item.ref, id);
          const position = item.position ?? { x: autoX, y: 200 };
          if (!item.position) autoX += 280;
          // Dynamic outputs have to be computed from the node's own field values,
          // exactly as the pipeline-load path does. `buildNodeConfig` always
          // returns `defaultDynamicOutputs: undefined`, so taking it verbatim gave
          // a `conditional-branch` node no `branch_*` handles at all — and
          // `isValidConnection` then rejected every edge the agent aimed at one,
          // while still placing the node. Same silent-edge-drop as a wrong handle
          // name, from the opposite direction.
          const dynamicOutputs = config.dynamicOutputSpec
            ? recomputeDynamicOutputs(config.dynamicOutputSpec, item.fieldValues ?? {})
            : config.defaultDynamicOutputs;
          builtNodes.push({
            id,
            type: 'aiNode',
            position,
            data: {
              nodeId: item.spec.nodeId,
              version: item.spec.version,
              type: item.spec.nodeId,
              label: config.label,
              config,
              fieldValues: item.fieldValues ?? {},
              status: 'idle',
              dynamicOutputs,
            },
          });
        }

        let edgesAdded = 0;
        let edgesRejected = 0;

        set((state) => {
          const past = pushPast(state);
          // Unique labels across existing + newly added nodes.
          const existingLabels = state.nodes.map((n) => n.data.label);
          const takenAliases = state.nodes.map((n) => effectiveAlias(n.data));
          const labelled = builtNodes.map((n) => {
            const uniqueLabel = computeUniqueNodeLabel(n.data.label, existingLabels);
            existingLabels.push(uniqueLabel);
            const alias = ensureUniqueAlias(generateAlias(uniqueLabel), takenAliases);
            takenAliases.push(alias);
            return { ...n, data: { ...n.data, label: uniqueLabel, alias } };
          });
          const newNodes = [...state.nodes, ...labelled];

          // Build edges, validating each against the same rules the UI enforces
          // on manual connect (self/type/maxConnections). Accumulate onto the
          // growing edge list so maxConnections counts the change set's own edges.
          const newEdges: Edge[] = [...state.edges];
          for (const c of addConnections) {
            const source = refToId.get(c.from);
            const target = refToId.get(c.to);
            if (!source || !target) {
              edgesRejected += 1;
              continue;
            }
            const connection: Connection = {
              source,
              target,
              sourceHandle: c.fromHandle,
              targetHandle: c.toHandle,
            };
            if (!isValidConnection(connection, newNodes, newEdges)) {
              edgesRejected += 1;
              continue;
            }
            newEdges.push({
              id: `${source}-${c.fromHandle}-${target}-${c.toHandle}`,
              source,
              target,
              sourceHandle: c.fromHandle,
              targetHandle: c.toHandle,
            });
            edgesAdded += 1;
          }

          const hash = computeStateHash(newNodes, newEdges);
          return {
            past,
            future: [],
            nodes: newNodes,
            edges: newEdges,
            isDirty: hash !== state.lastSavedSnapshot,
          };
        });

        return { nodesAdded: builtNodes.length, edgesAdded, edgesRejected };
      },

      replaceGraph: (nodes: WorkflowNode[], edges: Edge[]) => {
        set((state) => {
          const past = pushPast(state);
          const hash = computeStateHash(nodes, edges);
          return {
            past,
            future: [],
            nodes,
            edges,
            isDirty: hash !== state.lastSavedSnapshot,
          };
        });
      },

      addSubgraph: (added: WorkflowNode[], addedEdges: Edge[]) => {
        if (added.length === 0) return;
        set((state) => {
          const past = pushPast(state);
          const ids = new Set(added.map((n) => n.id));
          const newNodes = [
            ...state.nodes.map((n) => ({ ...n, selected: false }) as WorkflowNode),
            ...added.map((n) => ({ ...n, selected: true }) as WorkflowNode),
          ];
          const newEdges = [...state.edges, ...addedEdges];
          const hash = computeStateHash(newNodes, newEdges);
          return {
            past,
            future: [],
            nodes: newNodes,
            edges: newEdges,
            selectedNodeIds: [...ids],
            isDirty: hash !== state.lastSavedSnapshot,
          };
        });
      },

      removeNodes: (nodeIds: string[]) => {
        set((state) => {
          const past = pushPast(state);
          const newNodes = state.nodes.filter((node) => !nodeIds.includes(node.id));
          const newEdges = state.edges.filter(
            (edge) => !nodeIds.includes(edge.source) && !nodeIds.includes(edge.target)
          );
          const hash = computeStateHash(newNodes, newEdges);
          return {
            past,
            future: [],

            nodes: newNodes,
            edges: newEdges,
            selectedNodeIds: state.selectedNodeIds.filter((id) => !nodeIds.includes(id)),
            isDirty: hash !== state.lastSavedSnapshot,
          };
        });
      },

      addEdges: (added) => {
        if (added.length === 0) return;
        set((state) => {
          const ids = new Set(state.edges.map((e) => e.id));
          const fresh = added.filter((e) => !ids.has(e.id));
          if (fresh.length === 0) return {};
          const past = pushPast(state);
          const newEdges = [...state.edges, ...fresh];
          const hash = computeStateHash(state.nodes, newEdges);
          return { past, future: [], edges: newEdges, isDirty: hash !== state.lastSavedSnapshot };
        });
      },

      updateNodesData: (updates) => {
        if (updates.length === 0) return;
        set((state) => {
          const byId = new Map(updates.map((u) => [u.id, u.data]));
          const past = pushPast(state);
          const newNodes = state.nodes.map((n) => {
            const d = byId.get(n.id);
            return d ? ({ ...n, data: { ...n.data, ...d } } as WorkflowNode) : n;
          });
          const hash = computeStateHash(newNodes, state.edges);
          return { past, future: [], nodes: newNodes, isDirty: hash !== state.lastSavedSnapshot };
        });
      },

      removeBlock: (blockInstanceId: string) => {
        const ids = get()
          .nodes.filter((n) => n.data.blockInstanceId === blockInstanceId)
          .map((n) => n.id);
        if (ids.length > 0) get().actions.removeNodes(ids);
      },

      ungroupBlock: (blockInstanceId: string) => {
        set((state) => {
          if (!state.nodes.some((n) => n.data.blockInstanceId === blockInstanceId)) return {};
          const past = pushPast(state);
          const newNodes = state.nodes.map((n) => {
            if (n.data.blockInstanceId !== blockInstanceId) return n;
            const data = { ...n.data };
            delete data.blockInstanceId;
            delete data.sourceBlockId;
            delete data.sourceBlockVersion;
            return { ...n, data } as WorkflowNode;
          });
          const hash = computeStateHash(newNodes, state.edges);
          return {
            past,
            future: [],
            nodes: newNodes,
            isDirty: hash !== state.lastSavedSnapshot,
          };
        });
      },

      updateNodeData: (nodeId: string, data: Partial<NodeData>) => {
        set((state) => {
          const past = pushPast(state);
          let newNodes = state.nodes.map((node) =>
            node.id === nodeId ? { ...node, data: { ...node.data, ...data } } : node
          );
          let newEdges = state.edges;

          // Dynamic output recomputation when node config has dynamicOutputs enabled
          const updatedNode = newNodes.find((n) => n.id === nodeId);
          if (updatedNode) {
            const reconciled = reconcileDynamicOutputs(updatedNode, newEdges);
            newEdges = reconciled.edges;
            newNodes = newNodes.map((node) => (node.id === nodeId ? reconciled.node : node));
          }

          const hash = computeStateHash(newNodes, newEdges);
          return {
            past,
            future: [],

            nodes: newNodes,
            edges: newEdges,
            isDirty: hash !== state.lastSavedSnapshot,
          };
        });
      },

      applyPanelCommit: (plan: PanelCommitPlan) => {
        set((state) => {
          if (!state.nodes.some((n) => n.id === plan.id)) return {};
          const past = pushPast(state);
          const renames = new Map(Object.entries(plan.renames));
          const updates = new Map(plan.versionUpdates.map((u) => [u.id, u]));
          const touched = new Set<string>([plan.id, ...updates.keys()]);

          let nodes = state.nodes.map((node) => {
            let data: NodeData = node.data;

            if (node.id === plan.id) {
              // Both copies of the parameters get the same object (design E32): a key
              // removed from one copy only would come back from the other on save.
              const values = withoutKeys(
                {
                  ...(data.configuration as Record<string, unknown> | undefined),
                  ...data.fieldValues,
                },
                plan.params.unset
              );
              Object.assign(values, plan.params.set);
              if (plan.joinPolicy !== undefined) {
                if (plan.joinPolicy === null) delete values[JOIN_POLICY_KEY];
                else values[JOIN_POLICY_KEY] = plan.joinPolicy;
              }
              if (plan.onFailure !== undefined) {
                if (plan.onFailure === null) delete values[ON_FAILURE_KEY];
                else values[ON_FAILURE_KEY] = plan.onFailure;
              }
              if (plan.stateDocuments !== undefined) {
                if (plan.stateDocuments === null) delete values[STATE_DOCUMENTS_KEY];
                else values[STATE_DOCUMENTS_KEY] = plan.stateDocuments;
              }
              data = { ...data, fieldValues: values, configuration: { ...values } };
              if (plan.label !== undefined) data = { ...data, label: plan.label };
              if (plan.alias !== undefined) data = { ...data, alias: plan.alias };
              if (plan.retryPolicy !== undefined) data = { ...data, retryPolicy: plan.retryPolicy };
              if (plan.note !== undefined) data = { ...data, note: plan.note };
              if (plan.timeoutSeconds !== undefined || plan.computeChoice !== undefined) {
                // One override per step: the node's compute type, the sizing keys the
                // step sets and its time limit. Nothing set is no override.
                const current = data.compute ?? null;
                const type = current?.type ?? plan.computeType;
                const keys =
                  plan.computeChoice !== undefined
                    ? (plan.computeChoice ?? {})
                    : {
                        ...(current?.profile ? { profile: current.profile } : {}),
                        ...(typeof current?.vcpu === 'number' ? { vcpu: current.vcpu } : {}),
                        ...(typeof current?.memoryMb === 'number'
                          ? { memoryMb: current.memoryMb }
                          : {}),
                      };
                const timeout =
                  plan.timeoutSeconds !== undefined
                    ? plan.timeoutSeconds
                    : (current?.timeoutSeconds ?? null);
                const empty = Object.keys(keys).length === 0 && timeout === null;
                data = {
                  ...data,
                  compute:
                    empty || !type
                      ? null
                      : { type, ...keys, ...(timeout !== null ? { timeoutSeconds: timeout } : {}) },
                };
              }
              if (plan.pins !== undefined) data = { ...data, faceOverrides: { ...plan.pins } };
              if (plan.preset !== undefined) {
                data = {
                  ...data,
                  sourcePresetId: plan.preset?.sourcePresetId ?? null,
                  sourcePresetVersion: plan.preset?.sourcePresetVersion ?? null,
                  sourcePresetRevision: plan.preset?.sourcePresetRevision ?? null,
                  sourcePresetOrigin: plan.preset?.sourcePresetOrigin ?? null,
                };
              }
            } else if (renames.size > 0) {
              data = {
                ...data,
                fieldValues: rewriteReferences(data.fieldValues ?? {}, renames),
                ...(data.configuration
                  ? { configuration: rewriteReferences(data.configuration, renames) }
                  : {}),
              };
            }

            const update = updates.get(node.id);
            if (update) {
              const kept = withoutKeys(
                {
                  ...(data.configuration as Record<string, unknown> | undefined),
                  ...data.fieldValues,
                },
                update.removeParams
              );
              Object.assign(kept, update.setParams ?? {});
              data = {
                ...data,
                version: update.version,
                ...(update.versionRange ? { versionRange: update.versionRange } : {}),
                fieldValues: kept,
                configuration: { ...kept },
                ...(data.faceOverrides
                  ? {
                      faceOverrides: withoutKeys(data.faceOverrides, update.removeParams) as Record<
                        string,
                        boolean
                      >,
                    }
                  : {}),
                ...(update.config ? { config: update.config } : {}),
              };
            }

            return data === node.data ? node : ({ ...node, data } as WorkflowNode);
          });

          const removed = new Set(plan.removedEdgeIds);
          let edges =
            removed.size > 0 ? state.edges.filter((e) => !removed.has(e.id)) : state.edges;

          nodes = nodes.map((node) => {
            if (!touched.has(node.id)) return node;
            const reconciled = reconcileDynamicOutputs(node, edges);
            edges = reconciled.edges;
            if (updates.get(node.id)?.config) {
              edges = dropEdgesOnMissingHandles(reconciled.node, edges);
            }
            return reconciled.node;
          });

          const hash = computeStateHash(nodes, edges);
          return {
            past,
            future: [],
            nodes,
            edges,
            isDirty: hash !== state.lastSavedSnapshot,
          };
        });
      },

      updateNodePosition: (nodeId: string, position: { x: number; y: number }) => {
        set((state) => {
          const newNodes = state.nodes.map((node) =>
            node.id === nodeId ? { ...node, position } : node
          );
          const hash = computeStateHash(newNodes, state.edges);
          return {
            nodes: newNodes,
            isDirty: hash !== state.lastSavedSnapshot,
          };
        });
      },

      setNodes: (nodes: WorkflowNode[]) => {
        set((state) => {
          const hash = computeStateHash(nodes, state.edges);
          return {
            nodes,
            isDirty: hash !== state.lastSavedSnapshot,
          };
        });
      },

      setNodesInFlight: (nodes: WorkflowNode[]) => {
        set({ nodes });
      },

      addEdge: (edge: Edge) => {
        set((state) => {
          const past = pushPast(state);
          const newEdges = [...state.edges, edge];
          const hash = computeStateHash(state.nodes, newEdges);
          return {
            past,
            future: [],

            edges: newEdges,
            isDirty: hash !== state.lastSavedSnapshot,
          };
        });
      },

      removeEdge: (edgeId: string) => {
        set((state) => {
          const past = pushPast(state);
          const newEdges = state.edges.filter((edge) => edge.id !== edgeId);
          const hash = computeStateHash(state.nodes, newEdges);
          return {
            past,
            future: [],

            edges: newEdges,
            isDirty: hash !== state.lastSavedSnapshot,
          };
        });
      },

      setEdges: (edges: Edge[]) => {
        set((state) => {
          const hash = computeStateHash(state.nodes, edges);
          return {
            edges,
            isDirty: hash !== state.lastSavedSnapshot,
          };
        });
      },

      setSelectedNodes: (nodeIds: string[]) => {
        set({ selectedNodeIds: nodeIds });
      },

      saveWorkflow: () => {
        const { metadata } = get();
        const currentVersion = metadata.currentVersion.version;
        const newVersion: WorkflowVersion = {
          version: currentVersion + 1,
          versionLabel: `V${currentVersion + 1}`,
          createdAt: new Date(),
          createdBy: 'current-user',
          deploymentStatus: metadata.currentVersion.deploymentStatus,
          isLatest: true,
        };

        // Mark previous versions as not latest
        const updatedHistory = metadata.versionHistory.map((v) => ({
          ...v,
          isLatest: false,
        }));

        set({
          metadata: {
            ...metadata,
            currentVersion: newVersion,
            versionHistory: [...updatedHistory, newVersion],
          },
        });
      },

      setWorkflowName: (name: string) => {
        const { metadata } = get();
        set({
          metadata: {
            ...metadata,
            name,
          },
        });
      },

      setWorkflowTeamId: (teamId: string | null) => {
        const { metadata } = get();
        set({
          metadata: {
            ...metadata,
            teamId,
          },
        });
      },

      setWorkflowRunAs: (runAs: { kind: 'user' | 'team'; id: string } | null) => {
        const { metadata } = get();
        set({
          metadata: {
            ...metadata,
            runAs,
          },
        });
      },

      setDeploymentStatus: (status: DeploymentStatusValue) => {
        const { metadata } = get();
        const updatedVersion = {
          ...metadata.currentVersion,
          deploymentStatus: status,
        };

        const updatedHistory = metadata.versionHistory.map((v) =>
          v.version === metadata.currentVersion.version ? updatedVersion : v
        );

        set({
          metadata: {
            ...metadata,
            currentVersion: updatedVersion,
            versionHistory: updatedHistory,
          },
        });
      },

      hydrateVersion: (
        version: number,
        status: DeploymentStatusValue,
        deployedVersion?: number | null
      ) => {
        const { metadata } = get();
        const label = `V${version}`;
        const hydrated: WorkflowVersion = {
          ...metadata.currentVersion,
          version,
          versionLabel: label,
          deploymentStatus: status,
          isLatest: true,
          deployedVersion: deployedVersion ?? null,
        };
        // Reflect the loaded version as the sole known entry until version
        // history is fetched from the backend; keep any existing entry for the
        // same version number rather than duplicating it.
        const existing = metadata.versionHistory.filter((v) => v.version !== version);
        set({
          metadata: {
            ...metadata,
            currentVersion: hydrated,
            versionHistory: [...existing, hydrated].sort((a, b) => a.version - b.version),
          },
        });
      },

      resetWorkflow: () => {
        set({
          ...initialState,
          metadata: createInitialMetadata(),
          lastSavedSnapshot: null,
          isDirty: false,
          past: [],
          future: [],
        });
      },

      checkpoint: () => {
        set((state) => {
          const past = pushPast(state);
          return past === state.past ? {} : { past, future: [] };
        });
      },

      undo: () => {
        set((state) => {
          const current = snapshotOf(state.nodes, state.edges);
          const currentHash = computeStateHash(current.nodes, current.edges);
          // A checkpoint taken for a mutation that never happened (drag start
          // with no move, a cancelled action) equals the current graph; an
          // undo that "restores" it would look like it did nothing. Skip those.
          let past = state.past;
          while (past.length > 0) {
            const top = past[past.length - 1];
            if (computeStateHash(top.nodes, top.edges) !== currentHash) break;
            past = past.slice(0, -1);
          }
          const previous = past[past.length - 1];
          if (!previous) return past === state.past ? {} : { past };
          const hash = computeStateHash(previous.nodes, previous.edges);
          return {
            nodes: previous.nodes,
            edges: previous.edges,
            past: past.slice(0, -1),
            future: [...state.future, current],
            selectedNodeIds: [],
            isDirty: hash !== state.lastSavedSnapshot,
          };
        });
      },

      redo: () => {
        set((state) => {
          const next = state.future[state.future.length - 1];
          if (!next) return {};
          const current = snapshotOf(state.nodes, state.edges);
          const hash = computeStateHash(next.nodes, next.edges);
          return {
            nodes: next.nodes,
            edges: next.edges,
            past: [...state.past, current],
            future: state.future.slice(0, -1),
            selectedNodeIds: [],
            isDirty: hash !== state.lastSavedSnapshot,
          };
        });
      },

      clearHistory: () => set({ past: [], future: [] }),

      markSaved: () => {
        const { nodes, edges } = get();
        const hash = computeStateHash(nodes, edges);
        set({
          lastSavedSnapshot: hash,
          isDirty: false,
        });
      },
    },
  }))
);

// PUBLIC API - Atomic Selectors

/**
 * Get workflow nodes
 */
export const useWorkflowNodes = () => useWorkflowStoreInternal((state) => state.nodes);

/**
 * One node by id (or null). Subscribes to that node's identity only, so a
 * component using it does not re-render when OTHER nodes move: with 18 nodes on
 * the canvas, every node re-rendered on every drag frame of any one of them
 * while they read the whole array.
 */
export const useWorkflowNode = (nodeId: string | null) =>
  useWorkflowStoreInternal((state) =>
    nodeId === null ? null : (state.nodes.find((n) => n.id === nodeId) ?? null)
  );

/** Undo / redo availability, for toolbar buttons and hotkey guards. */
export const useCanUndo = () => useWorkflowStoreInternal((state) => state.past.length > 0);
export const useCanRedo = () => useWorkflowStoreInternal((state) => state.future.length > 0);

/**
 * Get workflow edges
 */
export const useWorkflowEdges = () => useWorkflowStoreInternal((state) => state.edges);

/**
 * Get selected node IDs
 */
export const useSelectedNodeIds = () => useWorkflowStoreInternal((state) => state.selectedNodeIds);

/**
 * Get workflow metadata
 */
export const useWorkflowMetadata = () => useWorkflowStoreInternal((state) => state.metadata);

/**
 * Get workflow actions
 */
export const useWorkflowActions = () => useWorkflowStoreInternal((state) => state.actions);

/**
 * Get current deployment status
 */
export const useDeploymentStatus = () =>
  useWorkflowStoreInternal((state) => state.metadata.currentVersion.deploymentStatus);

/**
 * Get current version info
 */
export const useCurrentVersion = () =>
  useWorkflowStoreInternal((state) => state.metadata.currentVersion);

/**
 * Get version history
 */
export const useVersionHistory = () =>
  useWorkflowStoreInternal((state) => state.metadata.versionHistory);

/**
 * Get dirty state — true when canvas has unsaved changes
 */
export const useIsDirty = () => useWorkflowStoreInternal((state) => state.isDirty);

/**
 * Get last saved snapshot hash
 */
export const useLastSavedSnapshot = () =>
  useWorkflowStoreInternal((state) => state.lastSavedSnapshot);

// LEGACY EXPORT - For backward compatibility during migration
// TODO: Remove after all consumers are updated to use atomic selectors

/**
 * @deprecated Use atomic selectors instead (useWorkflowNodes, useWorkflowEdges, etc.)
 */
export const useWorkflowStore = useWorkflowStoreInternal;
