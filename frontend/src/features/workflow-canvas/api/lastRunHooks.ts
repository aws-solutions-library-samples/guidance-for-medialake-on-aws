/**
 * Reads behind "values from the last run" in the reference picker.
 *
 * Two questions, each asked only when the reader has turned the feature on:
 * which run was the pipeline's latest, and what did one step output in it.
 */

import { useExecutionsInfinite, useStepArtifacts } from '@/features/pipelines/api/executions';
import type { Execution } from '@/features/pipelines/types';
import { lastRunSamples } from '../utils/lastRunValues';

/**
 * The pipeline's most recent run, test runs included — while authoring, the
 * run a person just started from the editor IS the one they mean by "last".
 */
export function useLastRun(pipelineId: string | null) {
  const query = useExecutionsInfinite(
    {
      pipeline_id: pipelineId ?? '',
      include_test: true,
      sort_by: 'start_time',
      sort_order: 'desc',
    },
    { pageSize: 1, enabled: !!pipelineId }
  );
  const run = query.data?.pages[0]?.data.items[0] as Execution | undefined;
  return { run, isLoading: query.isLoading, isError: query.isError };
}

/**
 * One step's output in a run, as `path → short value`.
 *
 * `samples` is `null` when the step has no inline output in that run — it did
 * not run there, or the read failed — so the caller can say so rather than show
 * a list of fields with no values and no reason.
 */
export function useLastRunSamples(
  pipelineId: string | null,
  executionId: string | undefined,
  alias: string
) {
  // No discovery: only the step's own output document is wanted, and discovery
  // costs a listing of everything the step produced.
  const query = useStepArtifacts(pipelineId ?? undefined, executionId, alias, {
    enabled: !!pipelineId && !!executionId,
  });
  return {
    samples: query.data ? lastRunSamples(query.data.documents) : null,
    isLoading: query.isLoading,
  };
}
