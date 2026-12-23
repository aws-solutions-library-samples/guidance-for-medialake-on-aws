import { createFileRoute, useNavigate } from '@tanstack/react-router';
import { SearchPage } from '@/features/search/pages/SearchPage';
import { searchUrlSchema } from '@/features/search/url-state';

export const Route = createFileRoute('/_layout/search')({
  validateSearch: searchUrlSchema,
  component: SearchRoute,
});

function SearchRoute() {
  const urlState = Route.useSearch();
  const navigate = useNavigate({ from: Route.fullPath });
  return <SearchPage urlState={urlState} navigate={navigate} />;
}
