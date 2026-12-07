/**
 * Launching a bound workflow from an entity page.
 *
 * ## Why the BROWSER calls the pipelines API, not the entity service
 *
 * `POST /v1/pipelines/{workflowId}/executions` is gated at the edge on
 * `pipelines:execute` and then applies `authorize("trigger", pipeline)` against the
 * caller. A SigV4 service principal carries no claims, and the pipelines domain's
 * `_SERVICE_ACTION_PERMISSIONS` maps `view` / `deploy` / `delete` only — `trigger` is
 * absent, so a relay from the entity service is **denied by design**. Making it work would
 * need either a grant the entity service has no business holding or a forwarded bearer
 * token, and nothing in this repo forwards one.
 *
 * So the two decisions live in the two domains that own the facts:
 *
 * | decision | who | reads |
 * |---|---|---|
 * | may this reader be OFFERED the action | entities, in `summary.actionSlots` | claims, the definition, the deletion projection |
 * | may this reader RUN this pipeline | pipelines, on this call | claims, the pipeline row, per-pipeline grants, DEPLOYED |
 *
 * The consequence, stated rather than hidden: `pipelines:execute` is COARSER than the
 * per-pipeline `trigger` grant the offer cannot see (grants live in the pipelines domain's
 * permissions table and the domain boundary forbids reaching in). A reader holding the capability but no
 * grant on that specific pipeline IS offered the action and refused here — which is why
 * {@link launchRefusalKey} gives that refusal its own sentence instead of a generic
 * failure.
 *
 * ## 202, not 200
 *
 * The route validates and then ENQUEUES through the pipeline's trigger worker (the
 * start-path convergence: the worker is the only place executions are born). So the
 * response is `202` with a pre-minted `execution_id` — the id the worker will start
 * under. It is a real, deep-linkable id, and the run may not exist yet when the
 * confirmation renders. That is why the confirmation says "starting", not "started".
 */

import { useMutation } from '@tanstack/react-query';
import { api } from '@/shared/api';
import type { ApiResponse } from '@/shared/api';
import { ApiError } from '@/shared/api/errors';
import type { WorkflowLaunchInput } from '../view-renderer/workflowLaunch';

/** What the trigger route returns on 202. Snake_case — the pipelines domain's spelling. */
interface TriggerResponse {
  execution_id?: string;
  pipeline_id?: string;
  queued?: boolean;
}

export interface LaunchWorkflowArgs {
  workflowId: string;
  input: WorkflowLaunchInput;
}

export interface LaunchWorkflowResult {
  /** The execution id the worker starts under — the deep-link key. */
  executionId: string | null;
  workflowId: string;
}

/**
 * i18n key suffixes for the refusals worth their own sentence.
 *
 * Everything else collapses to `FAILED`. The three named ones are the three a READER can
 * act on, and each has a different next step:
 *
 * - `FORBIDDEN` — you may run workflows, but not this one. Ask an admin for the grant.
 *   This is the gap the offer cannot see, so it is the refusal most likely to be hit by
 *   somebody who did nothing wrong.
 * - `NOT_FOUND` — the pipelines domain does not have it. The offer's existence term refutes
 *   only on a deletion tombstone the projection actually RECEIVED, so a deletion this plane
 *   never heard about lands here — which means a refresh will offer it again, and the copy
 *   must not promise otherwise. It is an admin's problem (the drift plane flags the view for
 *   the author), so the sentence points there rather than telling the reader to retry.
 * - `NOT_RUNNABLE` — it exists and you may run it, but it is not deployed. A `400` from
 *   the route's DEPLOYED / state-machine checks.
 */
export const LAUNCH_REFUSAL = {
  FORBIDDEN: 'FORBIDDEN',
  NOT_FOUND: 'NOT_FOUND',
  NOT_RUNNABLE: 'NOT_RUNNABLE',
  FAILED: 'FAILED',
} as const;

export type LaunchRefusal = (typeof LAUNCH_REFUSAL)[keyof typeof LAUNCH_REFUSAL];

/**
 * Classify a launch failure into one of the four sentences.
 *
 * Reads `status` off `ApiError` rather than parsing a message: a message is prose that
 * changes, and the whole point of naming these three is that a reader gets a different
 * next step. A non-`ApiError` (a network drop, an aborted request) is `FAILED` — we do not
 * know which of the three it was, and guessing would tell somebody their permissions are
 * wrong when their wifi dropped.
 */
export function launchRefusalKey(error: unknown): LaunchRefusal {
  if (!ApiError.isApiError(error)) return LAUNCH_REFUSAL.FAILED;
  if (error.status === 401 || error.status === 403) return LAUNCH_REFUSAL.FORBIDDEN;
  if (error.status === 404) return LAUNCH_REFUSAL.NOT_FOUND;
  if (error.status === 400 || error.status === 409) return LAUNCH_REFUSAL.NOT_RUNNABLE;
  return LAUNCH_REFUSAL.FAILED;
}

/**
 * Post one launch.
 *
 * No `onSuccess` invalidation. The executions list is a different feature's cache and the
 * run does not exist yet at 202 — invalidating would refetch a list that cannot contain
 * it, and the executions surface already subscribes to its own realtime channel
 * (`useExecutionWebSocket`). The confirmation deep-links there instead, which is both
 * cheaper and correct.
 *
 * `executionId` is read defensively and may be `null`: the id is what makes the
 * confirmation deep-linkable, and a response that omitted it must still confirm the
 * launch rather than throwing away a run that really did start.
 */
export function useLaunchWorkflow() {
  return useMutation<LaunchWorkflowResult, unknown, LaunchWorkflowArgs>({
    mutationFn: async ({ workflowId, input }) => {
      const response = await api.post<ApiResponse<TriggerResponse>>(
        `pipelines/${encodeURIComponent(workflowId)}/executions`,
        { input }
      );
      const body = (response?.data ?? response) as TriggerResponse | undefined;
      const executionId = body?.execution_id;
      return {
        executionId: typeof executionId === 'string' && executionId ? executionId : null,
        workflowId,
      };
    },
    // A launch is an explicit user action with a visible outcome; retrying it silently
    // could start the same pipeline twice for one click. The pre-minted execution name is
    // a dedup pin server-side, but that only covers a retry the SERVER makes.
    retry: false,
  });
}
