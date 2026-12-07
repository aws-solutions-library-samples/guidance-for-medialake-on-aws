import { createFileRoute } from '@tanstack/react-router';
import { RequirePermission } from '@/authorization';
import { ReviewTypesPage } from '@/features/review/components/admin/ReviewTypesPage';

export const Route = createFileRoute('/_layout/settings/review-types')({
  component: RouteComponent,
});

function RouteComponent() {
  // Review-type admin is a reviews:admin surface — gate on manage/Review (the
  // CASL mapping for the `reviews:manage`/`reviews:admin` scope).
  return (
    <RequirePermission action="manage" subject="Review">
      <ReviewTypesPage />
    </RequirePermission>
  );
}
