import { createFileRoute } from '@tanstack/react-router';
import { ReactFlowProvider } from '@xyflow/react';
import { WorkflowCanvas, ExecutionReplayCanvas } from '@/features/workflow-canvas';
import { FeatureErrorBoundary } from '@/shared/components/errors';
import { RequirePermission } from '@/authorization';
import type { PipelineStateScope } from '@/features/pipelines/api/pipelineState';

interface CanvasSearch {
  /** When set, the canvas opens in read-only Visual Replay for this run. */
  executionId?: string;
  /** Replay a still-in-flight run — poll node statuses live. */
  live?: boolean;
  /** Deep link: open this step's detail drawer on mount (SFN state name). */
  step?: string;
  /** Deep link: which inspector tab to select (e.g. `logs`). */
  tab?: string;
  /** Deep link: open the State dialog at this scope (a step's "Open in State"). */
  stateScope?: PipelineStateScope;
  stateGroup?: string;
  stateName?: string;
  stateInstanceId?: string;
  stateExecutionId?: string;
}

const STATE_SCOPES: readonly PipelineStateScope[] = ['pipeline', 'step', 'execution', 'trigger'];
const str = (value: unknown) => (typeof value === 'string' ? value : undefined);

export const Route = createFileRoute('/_layout/workflows/canvas/$pipelineId')({
  validateSearch: (search: Record<string, unknown>): CanvasSearch => ({
    executionId: typeof search.executionId === 'string' ? search.executionId : undefined,
    live: search.live === true || search.live === 'true',
    step: typeof search.step === 'string' ? search.step : undefined,
    tab: typeof search.tab === 'string' ? search.tab : undefined,
    stateScope: STATE_SCOPES.find((scope) => scope === search.stateScope),
    stateGroup: str(search.stateGroup),
    stateName: str(search.stateName),
    stateInstanceId: str(search.stateInstanceId),
    stateExecutionId: str(search.stateExecutionId),
  }),
  component: WorkflowCanvasEditPage,
});

function WorkflowCanvasEditPage() {
  const { pipelineId } = Route.useParams();
  const {
    executionId,
    live,
    step,
    tab,
    stateScope,
    stateGroup,
    stateName,
    stateInstanceId,
    stateExecutionId,
  } = Route.useSearch();

  // Replay a historical run (read-only, as-ran graph + node statuses). Requires
  // only read on the workflow; editing chrome is hidden in replay mode.
  if (executionId) {
    return (
      <RequirePermission action="read" subject="Workflow">
        <FeatureErrorBoundary feature="Execution Replay">
          <div className="fixed inset-0 top-16">
            <ReactFlowProvider>
              <ExecutionReplayCanvas
                executionId={executionId}
                live={live}
                initialStepName={step}
                initialTab={tab}
              />
            </ReactFlowProvider>
          </div>
        </FeatureErrorBoundary>
      </RequirePermission>
    );
  }

  return (
    <RequirePermission action="update" subject="Workflow">
      <FeatureErrorBoundary feature="Workflow Canvas">
        <div className="fixed inset-0 top-16">
          <ReactFlowProvider>
            <WorkflowCanvas
              pipelineId={pipelineId}
              initialStateSelection={
                stateScope
                  ? {
                      scope: stateScope,
                      group: stateGroup,
                      name: stateName,
                      instanceId: stateInstanceId,
                      executionId: stateExecutionId,
                    }
                  : undefined
              }
            />
          </ReactFlowProvider>
        </div>
      </FeatureErrorBoundary>
    </RequirePermission>
  );
}
