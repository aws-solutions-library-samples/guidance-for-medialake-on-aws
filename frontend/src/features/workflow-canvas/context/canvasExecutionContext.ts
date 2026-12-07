/**
 * CanvasExecutionContext — execution identity + per-node step status for the
 * on-node preview region.
 *
 * Provided by WorkflowCanvas during a live test run and by
 * ExecutionReplayCanvas during historical replay. AINode consumes it to
 * decide whether its preview region renders (live-loading, ready, or the
 * honest unavailable state) and where to fetch from (the execution-scoped path).
 *
 * Null outside an execution context — the preview region never renders in
 * plain authoring mode.
 */

import { createContext, useContext } from 'react';

/** Minimal step-status shape the node needs (decoupled from pipelines types). */
export interface CanvasExecutionStep {
  /** Canonical step status (pending/running/succeeded/failed/reused/...). */
  status?: string;
}

export interface CanvasExecutionContextValue {
  pipelineId: string;
  executionId: string;
  /** True while the run is in flight (test runs); false in replay. */
  live: boolean;
  /**
   * Resolve the step record for a canvas node. Tries the node instance id
   * first (middleware-recorded), then the serializer alias (== SFN step name).
   */
  stepFor: (instanceId: string, alias?: string) => CanvasExecutionStep | undefined;
}

export const CanvasExecutionContext = createContext<CanvasExecutionContextValue | null>(null);

/** Current execution context, or null outside test-run/replay canvases. */
export function useCanvasExecution(): CanvasExecutionContextValue | null {
  return useContext(CanvasExecutionContext);
}
