import { createFileRoute } from '@tanstack/react-router';
import { RequirePermission } from '@/authorization';
import { AiModelsPage } from '@/features/ai/models';

/** `?tab=` selects the tab, so a tab can be linked to and survives a reload. */
export const Route = createFileRoute('/_layout/workflows/ai-models')({
  validateSearch: (search: Record<string, unknown>): { tab?: string } =>
    typeof search.tab === 'string' ? { tab: search.tab } : {},
  component: AiModelsRoute,
});

function AiModelsRoute() {
  return (
    <RequirePermission action="read" subject="Model">
      <AiModelsPage />
    </RequirePermission>
  );
}
