/**
 * Video Editor Route
 *
 * Sub-route of the asset detail page (`/assets/:id/edit`), reached from the
 * Edit button on video assets. The trailing underscore on `$assetId_` keeps
 * this route from nesting inside the detail route's component (same pattern
 * as `connectors.$connectorId_.explorer`). Browser back returns to the normal
 * asset detail view.
 */

import { createFileRoute, useNavigate } from '@tanstack/react-router';
import { VideoEditorPage } from '@/features/video-editor';
// Loader-time import from its own module (see $assetId.tsx): the barrel would
// keep the asset-detail UI, the entities barrel and MapLibre in the entry chunk.
import { assetDetailKeys } from '@/features/asset-detail/api/keys';
import { fetchAsset } from '@/features/asset-detail/api/queries';
import { DefaultNotFoundComponent } from '@/shared/components/errors';

export const Route = createFileRoute('/_layout/assets/$assetId_/edit')({
  loader: async ({ context: { queryClient }, params: { assetId } }) => {
    await queryClient.ensureQueryData({
      queryKey: assetDetailKeys.detail(assetId),
      queryFn: () => fetchAsset(assetId),
    });
  },
  errorComponent: DefaultNotFoundComponent,
  component: VideoEditorRoute,
});

function VideoEditorRoute() {
  const { assetId } = Route.useParams();
  const navigate = useNavigate();

  return (
    <VideoEditorPage
      assetId={assetId}
      onBack={() => navigate({ to: '/assets/$assetId', params: { assetId } })}
    />
  );
}
