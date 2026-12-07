/**
 * Canvas node update-availability — computed ONCE for the whole graph and shared
 * down to every node.
 *
 * Each `AINode` needs to know whether ITS node version is outdated, but the bulk
 * query is keyed by the WHOLE node set, so a node cannot ask on its own without
 * either fanning out N calls or mis-keying the cache. So the canvas runs the one
 * bulk read here and exposes a per-node lookup; nodes and the header both read
 * from it.
 *
 * Gated by the pipeline's template state (the Q4 rule): when the pipeline is
 * template-derived and current, node updates are suppressed entirely — the whole
 * graph shows no per-node badges, because the way to move those nodes is a new
 * template. The gate is applied here once rather than per node.
 */
import { createContext, useContext, useMemo, type ReactNode } from 'react';

import type { UpdateAvailability } from '@/shared/api/updateAvailability';
import {
  updateAvailabilityKeyOf,
  useTemplateUpdateAvailability,
} from '@/features/templates/api/updateAvailability';
import { shouldShowNodeUpdatesForState } from '@/shared/api/updateAvailabilityGate';
import {
  nodeUpdateKeyOf,
  useNodeUpdateAvailability,
  type NodeUpdateRef,
} from '../api/nodeUpdateAvailability';
import { useWorkflowNodes } from '../store';

interface NodeUpdateAvailabilityContextValue {
  /** The answer for one node instance, or undefined when there is nothing to show. */
  getNodeUpdate: (nodeId: string, version: string) => UpdateAvailability | undefined;
  /** How many of the graph's nodes have an update available or are deprecated. */
  outdatedCount: number;
}

const NodeUpdateAvailabilityContext = createContext<NodeUpdateAvailabilityContextValue>({
  getNodeUpdate: () => undefined,
  outdatedCount: 0,
});

export interface NodeUpdateAvailabilityProviderProps {
  /** The pipeline being edited; undefined for a new, unsaved one. */
  pipelineId?: string;
  children: ReactNode;
}

export function NodeUpdateAvailabilityProvider({
  pipelineId,
  children,
}: NodeUpdateAvailabilityProviderProps) {
  const nodes = useWorkflowNodes();

  // The pipeline's own template answer, from the same bulk endpoint the header
  // uses (react-query dedupes the two identical single-ref queries). Its `status`
  // IS the gate: no_lineage → hand-built (show node updates); current /
  // update_available → the template is the remedy path (suppress);
  // source_unavailable / unknown → show, nodes are the only remedy left.
  const templateRef = pipelineId
    ? { destination: 'pipelines', runtimeResourceId: pipelineId }
    : null;
  const { data: templateByRef } = useTemplateUpdateAvailability(templateRef ? [templateRef] : []);
  const templateStatus = templateRef
    ? templateByRef?.[updateAvailabilityKeyOf(templateRef)]?.status
    : undefined;
  const gated = shouldShowNodeUpdatesForState(templateStatus);

  const refs = useMemo<NodeUpdateRef[]>(() => {
    if (!gated) return [];
    const seen = new Set<string>();
    const out: NodeUpdateRef[] = [];
    for (const node of nodes) {
      const nodeId = node.data?.nodeId;
      const version = node.data?.version;
      if (!nodeId || !version) continue;
      const key = `${nodeId}@${version}`;
      if (seen.has(key)) continue;
      seen.add(key);
      out.push({ nodeId, version });
    }
    return out;
  }, [nodes, gated]);

  const { data: byRef } = useNodeUpdateAvailability(refs);

  const value = useMemo<NodeUpdateAvailabilityContextValue>(() => {
    const getNodeUpdate = (nodeId: string, version: string) => {
      if (!gated || !byRef) return undefined;
      const answer = byRef[nodeUpdateKeyOf({ nodeId, version })];
      if (!answer) return undefined;
      if (answer.state === 'update_available' || answer.deprecated) return answer;
      return undefined;
    };

    let outdatedCount = 0;
    if (gated && byRef) {
      const counted = new Set<string>();
      for (const node of nodes) {
        const nodeId = node.data?.nodeId;
        const version = node.data?.version;
        if (!nodeId || !version) continue;
        const answer = byRef[nodeUpdateKeyOf({ nodeId, version })];
        // Count per INSTANCE (two nodes on the same outdated version are two
        // things to update on the canvas), but a given instance once.
        if (answer && (answer.state === 'update_available' || answer.deprecated)) {
          if (!counted.has(node.id)) {
            counted.add(node.id);
            outdatedCount += 1;
          }
        }
      }
    }

    return { getNodeUpdate, outdatedCount };
  }, [byRef, gated, nodes]);

  return (
    <NodeUpdateAvailabilityContext.Provider value={value}>
      {children}
    </NodeUpdateAvailabilityContext.Provider>
  );
}

/** Per-node lookup + graph-level outdated count. */
export function useNodeUpdateAvailabilityContext(): NodeUpdateAvailabilityContextValue {
  return useContext(NodeUpdateAvailabilityContext);
}
