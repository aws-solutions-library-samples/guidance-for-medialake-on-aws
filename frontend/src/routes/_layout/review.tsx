import { createFileRoute, Outlet } from '@tanstack/react-router';
import { RequirePermission } from '@/authorization';

export const Route = createFileRoute('/_layout/review')({
  component: RouteComponent,
});

function RouteComponent() {
  // Render the nested review routes (index -> ReviewPage, $reviewId -> detail).
  // Gated on the Review CASL subject (reviews:read -> Review:read via
  // permissionMapping); the earlier Asset:read stopgap is retired now that the
  // Review subject is wired end-to-end.
  return (
    <RequirePermission action="read" subject="Review">
      <Outlet />
    </RequirePermission>
  );
}
