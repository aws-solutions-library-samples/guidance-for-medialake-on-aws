/**
 * Standalone Video Editor Route (`/editor`)
 *
 * A blank video editor reached from the main sidebar, independent of any asset.
 * Gated to editors and admins (anyone who can update assets). Videos are added
 * by dragging them from the asset bin onto the timeline.
 */

import { createFileRoute } from '@tanstack/react-router';
import { RequirePermission } from '@/authorization';
import { FeatureErrorBoundary } from '@/shared/components/errors';
import { StandaloneVideoEditorPage } from '@/features/video-editor';

export const Route = createFileRoute('/_layout/editor')({
  component: RouteComponent,
});

function RouteComponent() {
  return (
    <RequirePermission action="update" subject="Asset">
      <FeatureErrorBoundary feature="VideoEditor">
        <StandaloneVideoEditorPage />
      </FeatureErrorBoundary>
    </RequirePermission>
  );
}
