/**
 * Turn the panel's `(baseline, draft)` into one plan the store applies as one undo
 * step.
 *
 * The plan carries **changes, not a snapshot**: the node's parameters are a set of
 * keys to write and keys to remove, computed against the baseline. The store applies
 * them to the node as it is when Save is pressed, so an edit the assistant made to
 * another field while the panel was open is not overwritten.
 *
 * It also carries what Save does beyond the node itself:
 *
 * - `renames`: a changed Reference name, rewritten in every other node's references.
 * - `versionUpdates`: a staged node version, applied to **every** step of the node
 *   type, each with the parameters the target version does not declare (removed
 *   from its configuration and its pins) and, when the caller has the target version,
 *   the rebuilt handle config.
 * - `removedEdgeIds`: edges leaving a non-exclusive output port that no longer fires
 *   in the draft's configuration (the rewire warning).
 */

import type { Edge } from '@xyflow/react';
import type { NodeConfig, NodeData, StepRetryPolicy } from '../../types';
import type { NodeConnection, NodeFieldDescriptor } from '../../api/nodeTypes';
import { parameterDefaults } from '../../api/nodeTypes';
import { fires } from '../../utils/nodeConditions';
import { JOIN_POLICY_KEY, ON_FAILURE_KEY } from '../../utils/joinPolicy';
import { normalizeStateDocuments, STATE_DOCUMENTS_KEY } from '../../utils/nodeState';
import type { PresetProvenance } from '../../api/presetTypes';
import { sameValue, type PanelDraft, type StepComputeChoice } from './panelDraft';

export interface ParamChanges {
  set: Record<string, unknown>;
  unset: string[];
}

export interface VersionUpdate {
  /** Canvas node id of a step of the same node type. */
  id: string;
  version: string;
  /** Parameter names the target version does not declare. */
  removeParams: string[];
  /** The step's handles rebuilt from the target version; absent keeps the current ones. */
  config?: NodeConfig;
  /** Parameter values the target version derives differently (written to both copies). */
  setParams?: Record<string, unknown>;
  /** The range the save resolves the step from: `~<version>`, one per type. */
  versionRange?: string;
}

export interface PanelCommitPlan {
  /** Canvas node id of the step the panel edits. */
  id: string;
  params: ParamChanges;
  /** `null` restores the default (the key is removed). Absent: unchanged. */
  joinPolicy?: string | null;
  onFailure?: string | null;
  /** The slot → document mapping when it changed; `null` restores the slot names. */
  stateDocuments?: Record<string, string> | null;
  label?: string;
  alias?: string;
  /** The step's complete retry policy when it changed; `null` clears it (inherit). */
  retryPolicy?: StepRetryPolicy | null;
  /** The step's time limit when it changed; `null` restores the node's. */
  timeoutSeconds?: number | null;
  /** The node's compute type, which a new compute override takes. */
  computeType?: string;
  /** The step's sizing keys when they changed; `null` restores the node's own. */
  computeChoice?: StepComputeChoice | null;
  /** The note when it changed; `null` removes it. */
  note?: string | null;
  /** The step's complete pin overrides, when they changed. */
  pins?: Record<string, boolean>;
  /** Absent: unchanged. `null`: lineage cleared. */
  preset?: PresetProvenance | null;
  /** old alias → new alias. */
  renames: Record<string, string>;
  versionUpdates: VersionUpdate[];
  removedEdgeIds: string[];
}

/** The graph slice the plan reads. */
export interface PlanGraph {
  nodes: {
    id: string;
    data: Pick<NodeData, 'nodeId' | 'fieldValues' | 'faceOverrides'> & {
      configuration?: Record<string, unknown>;
    };
  }[];
  edges: Pick<Edge, 'id' | 'source' | 'sourceHandle'>[];
}

export interface PlanInput {
  id: string;
  baseline: PanelDraft;
  draft: PanelDraft;
  graph: PlanGraph;
  /** The parameters of the version the draft shows. */
  parameters: readonly NodeFieldDescriptor[];
  /** That version's output ports, for the ports that stop firing. */
  outputs?: readonly NodeConnection[];
  /**
   * Whether an output port is an exclusive outcome (only one of a set fires per run).
   * An unfired outcome's edge is idle, not broken, so it is never removed.
   */
  isExclusiveOutput?: (port: NodeConnection) => boolean;
  /** For a version update: each updated step's handles rebuilt from the target version. */
  targetConfig?: NodeConfig;
  /** The node's compute type (`lambda`, `fargate`, …), for a time limit the step sets. */
  computeType?: string;
}

function paramChanges(baseline: PanelDraft, draft: PanelDraft): ParamChanges {
  const set: Record<string, unknown> = {};
  const unset: string[] = [];
  const keys = new Set([...Object.keys(baseline.params), ...Object.keys(draft.params)]);
  for (const key of keys) {
    const inDraft = Object.prototype.hasOwnProperty.call(draft.params, key);
    if (!inDraft) {
      unset.push(key);
    } else if (!sameValue(baseline.params[key], draft.params[key])) {
      set[key] = draft.params[key];
    }
  }
  return { set, unset };
}

function storedValues(node: PlanGraph['nodes'][number]): Record<string, unknown> {
  return { ...(node.data.configuration ?? {}), ...(node.data.fieldValues ?? {}) };
}

export function planPanelCommit(input: PlanInput): PanelCommitPlan {
  const { id, baseline, draft, graph, parameters } = input;
  const plan: PanelCommitPlan = {
    id,
    params: paramChanges(baseline, draft),
    renames: {},
    versionUpdates: [],
    removedEdgeIds: [],
  };

  if (draft.step.joinPolicy !== baseline.step.joinPolicy) plan.joinPolicy = draft.step.joinPolicy;
  if (draft.step.onFailure !== baseline.step.onFailure) plan.onFailure = draft.step.onFailure;
  const draftDocs = normalizeStateDocuments(draft.step.stateDocuments ?? {});
  if (!sameValue(draftDocs, normalizeStateDocuments(baseline.step.stateDocuments ?? {}))) {
    plan.stateDocuments = draftDocs ?? null;
  }
  if (draft.step.label !== baseline.step.label) plan.label = draft.step.label;
  const retryOf = (s: PanelDraft['step']) => [s.maxAttempts, s.intervalSeconds, s.backoffRate];
  if (!sameValue(retryOf(draft.step), retryOf(baseline.step))) {
    const { maxAttempts, intervalSeconds, backoffRate } = draft.step;
    plan.retryPolicy =
      maxAttempts === null && intervalSeconds === null && backoffRate === null
        ? null
        : {
            ...(maxAttempts !== null ? { maxAttempts } : {}),
            ...(intervalSeconds !== null ? { intervalSeconds } : {}),
            ...(backoffRate !== null ? { backoffRate } : {}),
          };
  }
  if (draft.step.timeoutSeconds !== baseline.step.timeoutSeconds) {
    plan.timeoutSeconds = draft.step.timeoutSeconds;
    if (input.computeType) plan.computeType = input.computeType;
  }
  if (!sameValue(draft.step.compute, baseline.step.compute)) {
    plan.computeChoice = draft.step.compute;
    if (input.computeType) plan.computeType = input.computeType;
  }
  if (draft.step.note !== baseline.step.note) plan.note = draft.step.note;
  if (draft.step.alias !== baseline.step.alias) {
    plan.alias = draft.step.alias;
    plan.renames[baseline.step.alias] = draft.step.alias;
  }
  if (!sameValue(baseline.pins, draft.pins)) plan.pins = { ...draft.pins };
  if (!sameValue(baseline.preset, draft.preset)) plan.preset = draft.preset;

  if (draft.version !== baseline.version) {
    const self = graph.nodes.find((n) => n.id === id);
    const declared = new Set(parameters.map((p) => p.name));
    for (const node of graph.nodes) {
      if (!self || node.data.nodeId !== self.data.nodeId) continue;
      const removeParams =
        node.id === id
          ? []
          : Object.keys(storedValues(node)).filter(
              (key) =>
                !declared.has(key) &&
                key !== JOIN_POLICY_KEY &&
                key !== ON_FAILURE_KEY &&
                key !== STATE_DOCUMENTS_KEY
            );
      plan.versionUpdates.push({
        id: node.id,
        version: draft.version,
        removeParams,
        ...(input.targetConfig ? { config: input.targetConfig } : {}),
      });
    }
  }

  if (input.outputs && input.outputs.length > 0) {
    const defaults = parameterDefaults(parameters);
    const isExclusive = input.isExclusiveOutput ?? (() => false);
    const stopped = new Set(
      input.outputs
        .filter((port) => !isExclusive(port) && !fires(port, draft.params, defaults))
        .map((port) => port.name)
    );
    plan.removedEdgeIds = graph.edges
      .filter((e) => e.source === id && e.sourceHandle != null && stopped.has(e.sourceHandle))
      .map((e) => e.id);
  }

  return plan;
}

/** Whether the plan changes anything: Save with no change closes the panel and writes nothing. */
export function isEmptyPlan(plan: PanelCommitPlan): boolean {
  return (
    Object.keys(plan.params.set).length === 0 &&
    plan.params.unset.length === 0 &&
    plan.joinPolicy === undefined &&
    plan.onFailure === undefined &&
    plan.stateDocuments === undefined &&
    plan.label === undefined &&
    plan.alias === undefined &&
    plan.retryPolicy === undefined &&
    plan.timeoutSeconds === undefined &&
    plan.computeChoice === undefined &&
    plan.note === undefined &&
    plan.pins === undefined &&
    plan.preset === undefined &&
    plan.versionUpdates.length === 0 &&
    plan.removedEdgeIds.length === 0
  );
}
