import { createFileRoute } from '@tanstack/react-router';
import { ReactFlowProvider } from '@xyflow/react';
import { WorkflowCanvas } from '@/features/workflow-canvas';
import { FeatureErrorBoundary } from '@/shared/components/errors';
import { RequirePermission } from '@/authorization';

interface CanvasCreateSearch {
  /** Node ID from the catalog to pre-place on the blank canvas (e.g. from the AI assistant). */
  addNode?: string;
}

export const Route = createFileRoute('/_layout/workflows/canvas/')({
  validateSearch: (search: Record<string, unknown>): CanvasCreateSearch => ({
    addNode: typeof search.addNode === 'string' ? search.addNode : undefined,
  }),
  component: WorkflowCanvasPage,
});

function WorkflowCanvasPage() {
  const { addNode } = Route.useSearch();
  return (
    <RequirePermission action="update" subject="Workflow">
      <FeatureErrorBoundary feature="Workflow Canvas">
        <div className="fixed inset-0 top-16">
          <ReactFlowProvider>
            <WorkflowCanvas prefillNodeId={addNode} />
          </ReactFlowProvider>
        </div>
      </FeatureErrorBoundary>
    </RequirePermission>
  );
}
