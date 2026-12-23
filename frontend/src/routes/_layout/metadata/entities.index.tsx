import { createFileRoute } from '@tanstack/react-router';
import { EntitiesPage } from '@/features/entities/pages/EntitiesPage';
import { entitiesSearchSchema } from '@/features/entities/pages/entitiesSearchSchema';

export const Route = createFileRoute('/_layout/metadata/entities/')({
  validateSearch: entitiesSearchSchema,
  component: EntitiesRoute,
});

function EntitiesRoute() {
  const urlState = Route.useSearch();
  const navigate = Route.useNavigate();
  return <EntitiesPage urlState={urlState} navigate={navigate} />;
}
