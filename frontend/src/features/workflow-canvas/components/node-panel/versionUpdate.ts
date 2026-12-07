/**
 * planVersionUpdate — what moving a node type to another version does to every step of
 * that type on the canvas.
 *
 * For each step of the type, under the target version:
 * - the parameters the target does not declare are removed from its configuration and
 *   from its pins (PIPE_037 refuses a pin the version does not render);
 * - parameters the target derives are recomputed from the step's values;
 * - the step's handles are rebuilt from the target, and the edges that would be lost are
 *   listed: an edge on a port or input the target does not have, or on a port whose
 *   `fires_when` no longer holds;
 * - the step's range becomes `~<target>`, so the save resolves one range per type.
 *
 * The plan is a `PanelCommitPlan` the store applies as one undo step. Pure: no store,
 * no React, no network.
 */

import type { Edge } from '@xyflow/react';
import { nodeVersionParameters, parameterDefaults, type NodeVersion } from '../../api/nodeTypes';
import { buildNodeConfig } from '../../store/workflowStore';
import type { NodeData } from '../../types';
import { JOIN_POLICY_KEY, ON_FAILURE_KEY } from '../../utils/joinPolicy';
import { STATE_DOCUMENTS_KEY } from '../../utils/nodeState';
import { derive, fires, parseDerived } from '../../utils/nodeConditions';
import { specFromNodeVersion } from '../../utils/nodeSpec';
import { sameValue } from './panelDraft';
import type { PanelCommitPlan, VersionUpdate } from './panelCommit';

export interface UpdateGraph {
  nodes: {
    id: string;
    data: Pick<NodeData, 'nodeId' | 'label' | 'version' | 'fieldValues' | 'faceOverrides'> & {
      configuration?: Record<string, unknown>;
    };
  }[];
  edges: Pick<Edge, 'id' | 'source' | 'target' | 'sourceHandle' | 'targetHandle'>[];
}

export interface DroppedLink {
  edgeId: string;
  /** The step the link leaves, and the step it reaches, by name. */
  from: string;
  to: string;
}

export interface VersionUpdatePlan {
  /** The commit the store applies; its `id` is the first step of the type. */
  commit: PanelCommitPlan;
  /** How many steps change version. */
  steps: number;
  /** One per removed edge, for the confirm. */
  dropped: DroppedLink[];
  /** The update crosses a major version. */
  breaking: boolean;
}

function major(version: string | undefined): string {
  return (version ?? '').split('.')[0] ?? '';
}

/** Plan moving every step of `target.nodeId` to `target.version`. */
export function planVersionUpdate(target: NodeVersion, graph: UpdateGraph): VersionUpdatePlan {
  const parameters = nodeVersionParameters(target);
  const declared = new Set(parameters.map((p) => p.name));
  const defaults = parameterDefaults(parameters);
  const config = buildNodeConfig(specFromNodeVersion(target));
  const outputs = target.connections?.outputs ?? [];
  const outputNames = new Set(outputs.map((o) => o.name));
  const inputNames = new Set((target.connections?.inputs ?? []).map((i) => i.name));
  // A type with dynamic outputs grows handles from its values; those are reconciled by
  // the store, so only its static ports are checked here.
  const hasDynamicOutputs = config.dynamicOutputSpec !== undefined;
  const label = (id: string) => graph.nodes.find((n) => n.id === id)?.data.label ?? id;

  const steps = graph.nodes.filter((n) => n.data.nodeId === target.nodeId);
  const versionUpdates: VersionUpdate[] = [];
  const dropped: DroppedLink[] = [];
  let breaking = false;

  for (const step of steps) {
    if (major(step.data.version) !== major(target.version)) breaking = true;
    const stored = { ...(step.data.configuration ?? {}), ...(step.data.fieldValues ?? {}) };
    const removeParams = [
      ...new Set([
        ...Object.keys(stored).filter(
          (key) =>
            !declared.has(key) &&
            key !== JOIN_POLICY_KEY &&
            key !== ON_FAILURE_KEY &&
            key !== STATE_DOCUMENTS_KEY
        ),
        ...Object.keys(step.data.faceOverrides ?? {}).filter((key) => !declared.has(key)),
      ]),
    ];
    const kept = Object.fromEntries(
      Object.entries(stored).filter(([k]) => !removeParams.includes(k))
    );

    const setParams: Record<string, unknown> = {};
    for (const param of parameters) {
      if (param.derived === undefined || param.derived === null) continue;
      try {
        const { value } = derive(parseDerived(param.derived), kept, defaults);
        if (!sameValue(kept[param.name], value)) setParams[param.name] = value;
      } catch {
        // A malformed derived spec is the gates' business; leave the value as it is.
      }
    }
    const after = { ...kept, ...setParams };

    for (const edge of graph.edges) {
      const leaves = edge.source === step.id;
      const reaches = edge.target === step.id;
      if (!leaves && !reaches) continue;
      let lost = false;
      if (leaves && edge.sourceHandle != null) {
        const port = outputs.find((o) => o.name === edge.sourceHandle);
        if (port) lost = !fires(port, after, defaults);
        else lost = !hasDynamicOutputs && !outputNames.has(edge.sourceHandle);
      }
      if (reaches && edge.targetHandle != null && !inputNames.has(edge.targetHandle)) lost = true;
      if (lost && !dropped.some((d) => d.edgeId === edge.id)) {
        dropped.push({ edgeId: edge.id, from: label(edge.source), to: label(edge.target) });
      }
    }

    versionUpdates.push({
      id: step.id,
      version: target.version,
      removeParams,
      config,
      ...(Object.keys(setParams).length ? { setParams } : {}),
      versionRange: `~${target.version}`,
    });
  }

  return {
    commit: {
      id: steps[0]?.id ?? '',
      params: { set: {}, unset: [] },
      renames: {},
      versionUpdates,
      removedEdgeIds: dropped.map((d) => d.edgeId),
    },
    steps: steps.length,
    dropped,
    breaking,
  };
}
