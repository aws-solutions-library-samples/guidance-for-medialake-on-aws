/**
 * Pipeline Serializer
 *
 * Maps between Zustand workflow store format (ReactFlow nodes/edges)
 * and the Pipelines API payload format.
 */

import type { Edge } from '@xyflow/react';
import type {
  PipelineConfiguration,
  NodeConfig as ApiNodeConfig,
  RetryPolicy as ApiRetryPolicy,
  StepCompute as ApiStepCompute,
  EdgeConfig as ApiEdgeConfig,
  CreatePipelineInput,
} from '@/features/pipelines/types';
import {
  toPipelineSettingsRequest,
  type PipelineSettingsRequest,
} from '@/features/pipelines/model/pipelineSettings';

// Store Types (what the Zustand store holds)

export interface StoreNode {
  id: string;
  type: string;
  position: { x: number; y: number };
  data: {
    /** Node definition ID from the catalog. Required for settings/runtime lookup. */
    nodeId?: string;
    /** Pinned version of the node definition. */
    version?: string;
    /** The range the save resolves `version` from; set by a version update. */
    versionRange?: string;
    type: string;
    label: string;
    nodeType?: string;
    alias?: string;
    category?: string;
    executionPattern?: string;
    configuration?: Record<string, unknown>;
    /** The catalog-derived display config; its `category` is the node's catalog category. */
    config?: { category?: string };
    fieldValues?: Record<string, unknown>;
    /** Preset provenance — recorded when a preset is applied. */
    sourcePresetId?: string | null;
    sourcePresetVersion?: string | null;
    sourcePresetRevision?: number | null;
    sourcePresetOrigin?: string | null;
    /** Block provenance — the saved subgraph that placed this node. */
    sourceBlockId?: string | null;
    sourceBlockVersion?: string | null;
    blockInstanceId?: string | null;
    blockMemberId?: string | null;
    blockPresetId?: string | null;
    /** Trigger-declared event params — round-tripped verbatim. */
    eventParams?: Record<string, string> | null;
    [key: string]: unknown;
  };
  measured?: { width?: number; height?: number };
}

/**
 * A pipeline's `configuration.settings`, in the shape the API accepts on write
 * (`retryAttempts`, `timeout`, `maxConcurrentExecutions`). The canvas has no
 * settings editor; it carries what the pipeline was loaded with back on Save.
 */
export type PipelineSettings = PipelineSettingsRequest;

export interface PipelinePayload extends CreatePipelineInput {
  name: string;
  description?: string;
  configuration: PipelineConfiguration;
}

// Serialization: Store → API Payload

/**
 * Serialize Zustand store state into a Pipelines API payload.
 */
/** Keys a node's configuration must not carry: the step's own settings live on the node.
 * `label` is not one of them: the step name is the node's `label`, so a `label` in the
 * configuration is a parameter (contact-sheet's, for one). */
const STEP_KEYS = ['__faceOverrides'];

function withoutStepKeys(values: Record<string, unknown>): Record<string, unknown> {
  const out = { ...values };
  for (const key of STEP_KEYS) delete out[key];
  return out;
}

export function serializePipeline(
  nodes: StoreNode[],
  edges: Edge[],
  settings?: PipelineSettings,
  metadata?: { name: string; description?: string }
): PipelinePayload {
  const aliases = assignAliases(nodes);
  const apiNodes: ApiNodeConfig[] = nodes.map((n) => ({
    nodeType: n.data.nodeType ?? n.data.type ?? 'unknown',
    instanceId: n.id,
    alias: aliases.get(n.id) as string,
    // The catalog category lives on `config` for every node added on the canvas (a drop,
    // a block, the assistant); `data.category` is set only on some load paths. Falling
    // straight to 'flow' saved every canvas-built trigger as a flow node, so the server's
    // redeploy check counted it as a deployable step and showed "Redeploy to apply" on
    // every deployed pipeline (found on a test deployment).
    category: n.data.category ?? n.data.config?.category ?? 'flow',
    executionPattern: (n.data.executionPattern as ApiNodeConfig['executionPattern']) ?? 'lambda',
    // Node parameters only; the step's own settings are node fields.
    configuration: withoutStepKeys({
      ...(n.data.configuration ?? {}),
      ...(n.data.fieldValues ?? {}),
    }),
    label: n.data.label,
    ...(n.data.faceOverrides && Object.keys(n.data.faceOverrides).length > 0
      ? { faceOverrides: n.data.faceOverrides as Record<string, boolean> }
      : {}),
    ...(n.data.retryPolicy ? { retryPolicy: n.data.retryPolicy as ApiRetryPolicy } : {}),
    ...(n.data.compute ? { compute: n.data.compute as ApiStepCompute } : {}),
    ...(n.data.note ? { note: n.data.note as string } : {}),
    position: n.position,
    version: n.data.version,
    ...(n.data.versionRange ? { versionRange: n.data.versionRange } : {}),
    // Preset provenance — lineage only, ignored by deploy/digests.
    // Keys are only emitted when the instance actually carries provenance
    // so payloads for preset-less nodes are byte-identical to before.
    ...(n.data.sourcePresetId
      ? {
          sourcePresetId: n.data.sourcePresetId,
          sourcePresetVersion: n.data.sourcePresetVersion ?? undefined,
          sourcePresetRevision: n.data.sourcePresetRevision ?? undefined,
          sourcePresetOrigin: n.data.sourcePresetOrigin ?? undefined,
        }
      : {}),
    // Block provenance — also lineage only. Without it a saved block reloads as
    // ungrouped nodes: the canvas groups by `blockInstanceId`, and nothing else
    // records which placement a node came from.
    ...(n.data.blockInstanceId
      ? {
          blockInstanceId: n.data.blockInstanceId,
          sourceBlockId: n.data.sourceBlockId ?? undefined,
          sourceBlockVersion: n.data.sourceBlockVersion ?? undefined,
          blockMemberId: n.data.blockMemberId ?? undefined,
          blockPresetId: n.data.blockPresetId ?? undefined,
        }
      : {}),
    // Event params — a node-level field, not configuration. Emitted only when
    // declared, so every other node's payload is unchanged; a Save that dropped it
    // would silently empty every run's params.
    ...(n.data.eventParams && Object.keys(n.data.eventParams).length > 0
      ? { eventParams: n.data.eventParams }
      : {}),
  }));

  const apiEdges: ApiEdgeConfig[] = edges.map((e) => ({
    id: e.id,
    source: e.source,
    target: e.target,
    sourceHandle: e.sourceHandle ?? undefined,
    targetHandle: e.targetHandle ?? undefined,
    dataType: (e.data as Record<string, unknown> | undefined)?.dataType as string | undefined,
    // Carried through, never re-derived. `isPrimary` decides which upstream a
    // multi-input node sees as `inputs.data` (the ASL orders `input_sources`
    // primary-first), so omitting it here rewrote every edge as non-primary on
    // Save and handed such a node the wrong primary input — see EdgeConfig.
    isPrimary: (e.data as Record<string, unknown> | undefined)?.isPrimary as boolean | undefined,
  }));

  return {
    name: metadata?.name ?? 'Untitled Pipeline',
    description: metadata?.description,
    configuration: {
      nodes: apiNodes,
      edges: apiEdges,
      // Allowlisted, never passed through: a GET's settings also carry keys the
      // request model refuses (`identity`), and an empty object would reset every
      // setting to the API defaults.
      settings: toPipelineSettingsRequest(settings),
    },
  };
}

// Deserialization: API Response → Store Format

/**
 * Deserialize a Pipelines API response into Zustand store format.
 */
export function deserializePipeline(config: PipelineConfiguration): {
  nodes: StoreNode[];
  edges: Edge[];
  settings: PipelineSettings;
} {
  const nodes: StoreNode[] = (config.nodes ?? []).map((n) => {
    // Support both `position` (new) and `parameters.position` (legacy)
    const params = n.configuration ?? n.parameters ?? {};
    const position = (n.position as { x: number; y: number } | undefined) ??
      (params?.position as { x: number; y: number } | undefined) ?? {
        x: 0,
        y: 0,
      };
    // The step's name is the node field. An older body without one is named by its
    // alias; its `configuration.label` stays an ordinary parameter.
    const label = n.label ?? n.alias ?? n.nodeType;
    const persistedNodeId = params?.__nodeId as string | undefined;
    const persistedVersion = n.version ?? (params?.__version as string | undefined);
    const persistedFaceOverrides = n.faceOverrides ?? undefined;

    // Strip serializer-internal keys from parameters so they aren't surfaced
    // as user-editable fields.
    const restParams = { ...params };
    delete restParams.position;
    delete restParams.__nodeId;
    delete restParams.__version;
    delete restParams.__faceOverrides;

    return {
      id: n.instanceId,
      type: 'aiNode',
      position,
      data: {
        nodeId: persistedNodeId ?? n.nodeType,
        version: persistedVersion,
        type: n.nodeType,
        label,
        nodeType: n.nodeType,
        alias: n.alias,
        ...(n.versionRange ? { versionRange: n.versionRange } : {}),
        category: n.category,
        executionPattern: n.executionPattern,
        configuration: restParams,
        fieldValues: restParams,
        ...(persistedFaceOverrides ? { faceOverrides: persistedFaceOverrides } : {}),
        ...(n.retryPolicy ? { retryPolicy: n.retryPolicy } : {}),
        ...(n.compute ? { compute: n.compute } : {}),
        ...(n.note ? { note: n.note } : {}),
        ...(n.sourcePresetId
          ? {
              sourcePresetId: n.sourcePresetId,
              sourcePresetVersion: n.sourcePresetVersion ?? undefined,
              sourcePresetRevision: n.sourcePresetRevision ?? undefined,
              sourcePresetOrigin: n.sourcePresetOrigin ?? undefined,
            }
          : {}),
        ...(n.blockInstanceId
          ? {
              blockInstanceId: n.blockInstanceId,
              sourceBlockId: n.sourceBlockId ?? undefined,
              sourceBlockVersion: n.sourceBlockVersion ?? undefined,
              blockMemberId: n.blockMemberId ?? undefined,
              blockPresetId: n.blockPresetId ?? undefined,
            }
          : {}),
        ...(n.eventParams && Object.keys(n.eventParams).length > 0
          ? { eventParams: { ...n.eventParams } }
          : {}),
      },
    };
  });

  const edges: Edge[] = (config.edges ?? []).map((e) => {
    // Both are edge FACTS the canvas only carries: it renders neither, and the
    // serializer reads them straight back out of `data` on Save. `isPrimary` has
    // to survive the trip — a pipeline is opened, one node is edited, and the
    // Save must not silently demote the primary edge of every multi-input node.
    const data: Record<string, unknown> = {};
    if (e.dataType !== undefined) data.dataType = e.dataType;
    if (e.isPrimary !== undefined) data.isPrimary = e.isPrimary;
    return {
      id: e.id,
      source: e.source,
      target: e.target,
      sourceHandle: e.sourceHandle ?? null,
      targetHandle: e.targetHandle ?? null,
      data: Object.keys(data).length > 0 ? data : undefined,
    };
  });

  return {
    nodes,
    edges,
    settings: toPipelineSettingsRequest(config.settings),
  };
}

// Alias Helpers

/**
 * Generate a URL-safe alias from a node title.
 * Converts to lowercase, replaces spaces/special chars with underscores,
 * and truncates to 32 characters.
 */
export function generateAlias(title: string): string {
  return (
    title
      .toLowerCase()
      .replace(/[^a-z0-9_]/g, '_')
      .replace(/_+/g, '_')
      .replace(/^_|_$/g, '')
      .slice(0, 32) || 'node'
  );
}

/**
 * The alias each node is saved under. An explicit alias is kept as is; a node
 * without one gets the alias generated from its label, de-duplicated against
 * every alias already taken. Without that, two instances of a long-titled node
 * ("X" and "X (2)") both truncate to the same 32-character alias and the save is
 * refused (PIPE_017). This is the alias the alias editor already displays.
 */
function assignAliases(nodes: StoreNode[]): Map<string, string> {
  const taken = nodes.map((n) => n.data.alias).filter((a): a is string => Boolean(a));
  const out = new Map<string, string>();
  for (const n of nodes) {
    if (n.data.alias) {
      out.set(n.id, n.data.alias);
      continue;
    }
    const alias = ensureUniqueAlias(generateAlias(n.data.label), taken);
    taken.push(alias);
    out.set(n.id, alias);
  }
  return out;
}

/** Longest alias the backend accepts (`PIPE_023`: `[a-z0-9_]{1,32}`). */
export const MAX_ALIAS_LENGTH = 32;

/**
 * Ensure alias uniqueness within a set of existing aliases.
 * Appends _2, _3, etc. if the alias already exists, trimming the base so the
 * result never exceeds {@link MAX_ALIAS_LENGTH} — a 32-character alias plus
 * `_2` would otherwise be refused when the pipeline is saved.
 */
export function ensureUniqueAlias(alias: string, existingAliases: string[]): string {
  if (!existingAliases.includes(alias)) return alias;

  const withSuffix = (n: number): string => {
    const suffix = `_${n}`;
    return `${alias.slice(0, MAX_ALIAS_LENGTH - suffix.length)}${suffix}`;
  };
  let counter = 2;
  let candidate = withSuffix(counter);
  while (existingAliases.includes(candidate)) {
    counter++;
    candidate = withSuffix(counter);
  }
  return candidate;
}
