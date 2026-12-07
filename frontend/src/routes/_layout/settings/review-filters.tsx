import { createFileRoute } from '@tanstack/react-router';
import { RequirePermission } from '@/authorization';
import { ReviewFiltersPage } from '@/features/review/components/admin/ReviewFiltersPage';

export const Route = createFileRoute('/_layout/settings/review-filters')({
  component: RouteComponent,
});

function RouteComponent() {
  // Every reader keeps their own filters; shared ones are gated server-side (reviews:admin).
  return (
    <RequirePermission action="read" subject="Review">
      <ReviewFiltersPage />
    </RequirePermission>
  );
}
