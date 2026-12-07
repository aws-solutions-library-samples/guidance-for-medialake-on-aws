/**
 * Permission Set Detail Page
 *
 * Route: /settings/permissions/$permissionSetId
 */

import { createFileRoute } from '@tanstack/react-router';
import { PermissionSetDetail } from '@/features/settings/permissions/components/PermissionSetDetail';

export const Route = createFileRoute('/_layout/settings/permissions/$permissionSetId')({
  component: PermissionSetDetailPage,
});

function PermissionSetDetailPage() {
  const { permissionSetId } = Route.useParams();

  return (
    <div className="mx-auto max-w-screen-2xl px-6 py-6">
      <PermissionSetDetail permissionSetId={permissionSetId} />
    </div>
  );
}
