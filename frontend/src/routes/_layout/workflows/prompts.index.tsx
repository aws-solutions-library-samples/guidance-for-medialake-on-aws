import { createFileRoute } from '@tanstack/react-router';
import { QueryErrorResetBoundary } from '@tanstack/react-query';
import { RequirePermission } from '@/authorization';
import { FeatureErrorBoundary } from '@/shared/components/errors';
import { PromptsCatalogPage } from '@/features/prompts/PromptsCatalogPage';

export const Route = createFileRoute('/_layout/workflows/prompts/')({
  component: PromptsRoute,
});

function PromptsRoute() {
  return (
    <RequirePermission action="read" subject="Prompt">
      <QueryErrorResetBoundary>
        {({ reset }) => (
          <FeatureErrorBoundary feature="Prompts" onReset={reset}>
            <PromptsCatalogPage />
          </FeatureErrorBoundary>
        )}
      </QueryErrorResetBoundary>
    </RequirePermission>
  );
}
