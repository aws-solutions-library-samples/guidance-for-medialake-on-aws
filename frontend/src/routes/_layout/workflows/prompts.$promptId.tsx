import { createFileRoute } from '@tanstack/react-router';
import { QueryErrorResetBoundary } from '@tanstack/react-query';
import { RequirePermission } from '@/authorization';
import { FeatureErrorBoundary } from '@/shared/components/errors';
import { PromptDetailPage } from '@/features/prompts/PromptDetailPage';

export const Route = createFileRoute('/_layout/workflows/prompts/$promptId')({
  component: PromptDetailRoute,
});

function PromptDetailRoute() {
  const { promptId } = Route.useParams();
  return (
    <RequirePermission action="read" subject="Prompt">
      <QueryErrorResetBoundary>
        {({ reset }) => (
          <FeatureErrorBoundary feature="PromptDetail" onReset={reset}>
            <PromptDetailPage promptId={promptId} />
          </FeatureErrorBoundary>
        )}
      </QueryErrorResetBoundary>
    </RequirePermission>
  );
}
