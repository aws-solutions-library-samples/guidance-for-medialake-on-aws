/**
 * Writer label + canvas link for a workflow-written metadata version.
 *
 * A version written by a pipeline records two ids and no names: `executionId`
 * (the run) and `createdByRunId` (the NODE run — the one step that did the
 * write). Neither can be shown to a reader as-is, and neither on its own gets
 * them anywhere. Resolved here, together, they become one thing: a link to the
 * canvas replay of that run with that node selected.
 *
 * - the execution read gives the pipeline's id and display name
 * - the timeline read gives `nodeRunId → stepName`, so the node-run id the
 *   version stored — which "cannot be turned into a name by any read API" on
 *   its own — resolves to the step the canvas can highlight
 *
 * The pipeline id is NOT derived from the execution id. Most execution ids
 * embed it (`{pipelineId}-{suffix}`), but manual and rerun executions are
 * `manual-…` / `rerun-…`, so the only reliable source is the execution record.
 *
 * Both reads are already cached per execution by TanStack Query; a card, its
 * history rows and a compare header all share them.
 */

import { useMemo } from 'react';
import { useExecution, useExecutionTimeline } from '@/features/pipelines/api/executions';

export interface WriterLabelSource {
  executionId?: string | null;
  /** The node run that performed the write. */
  createdByRunId?: string | null;
}

export interface WorkflowWriter {
  /** Pipeline display name, when resolvable. */
  pipelineName?: string;
  /** Canvas link target, when the execution resolved. */
  link?: {
    pipelineId: string;
    executionId: string;
    /** The writing step, when the node run matched a timeline entry. */
    step?: string;
  };
  /** Human label for the writing step (`update_asset_metadata`), when known. */
  stepName?: string;
}

/**
 * Resolve a workflow write to its pipeline name and canvas link.
 *
 * Issues no requests for a user-written version (no `executionId`).
 */
export function useWorkflowWriter(source: WriterLabelSource | null | undefined): WorkflowWriter {
  const executionId = source?.executionId ?? null;
  const runId = source?.createdByRunId ?? null;

  const { data: execution } = useExecution(executionId);
  const { data: timeline } = useExecutionTimeline(executionId ?? undefined);

  return useMemo(() => {
    const pipelineName =
      typeof execution?.pipelineName === 'string' && execution.pipelineName.trim()
        ? execution.pipelineName
        : undefined;
    const pipelineId = execution?.pipelineId;
    const step = runId ? timeline?.find((entry) => entry.nodeRunId === runId)?.stepName : undefined;

    return {
      pipelineName,
      stepName: step,
      link:
        pipelineId && executionId
          ? { pipelineId, executionId, step: step ?? undefined }
          : undefined,
    };
  }, [execution, timeline, executionId, runId]);
}

/**
 * Pipeline display name only — the original shape of this module, kept for
 * callers that want the label and nothing else.
 */
export function usePipelineWriterName(
  provenance: WriterLabelSource | null | undefined
): string | undefined {
  return useWorkflowWriter(provenance).pipelineName;
}
