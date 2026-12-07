import { createFileRoute } from '@tanstack/react-router';
import { RequirePermission } from '@/authorization';
import { ReviewQueuesPage } from '@/features/review/components/admin/ReviewQueuesPage';

export const Route = createFileRoute('/_layout/settings/review-queues')({
  component: RouteComponent,
});

function RouteComponent() {
  // Queue admin is a reviews:admin surface — gate on manage/Review.
  return (
    <RequirePermission action="manage" subject="Review">
      <ReviewQueuesPage />
    </RequirePermission>
  );
}
