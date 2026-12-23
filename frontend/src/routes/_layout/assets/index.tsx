import { createFileRoute, useNavigate } from '@tanstack/react-router';
import { AssetsPage } from '@/features/assets/pages/AssetsPage';
import { assetsSearchSchema } from '@/features/assets/pages/assetsSearchSchema';

export const Route = createFileRoute('/_layout/assets/')({
  validateSearch: assetsSearchSchema,
  component: AssetsRoute,
});

function AssetsRoute() {
  const urlState = Route.useSearch();
  const navigate = useNavigate({ from: Route.fullPath });
  return <AssetsPage urlState={urlState} navigate={navigate} />;
}
