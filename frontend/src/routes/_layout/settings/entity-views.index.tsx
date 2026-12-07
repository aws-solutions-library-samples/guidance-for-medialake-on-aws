import { createFileRoute, useNavigate } from '@tanstack/react-router';
import { ViewsManagementRoute } from '@/features/entity-view-builder';

export const Route = createFileRoute('/_layout/settings/entity-views/')({
  component: EntityViewsManagementPage,
});

/**
 * The views management surface, mounted inside the app shell.
 *
 * The gate (tenant feature flag AND authoring permission) lives in the feature component,
 * matching the sibling editor route: only the component can render the two different
 * refusals a disabled feature and a missing grant deserve, and `beforeLoad` would have to
 * pick one.
 *
 * The error boundary lives inside `ViewsManagementRoute` rather than here, because the
 * surface also owns the `QueryErrorResetBoundary` its retry needs — wrapping again here
 * would put two boundaries around one tree and make the inner reset unreachable.
 *
 * `onEditView` is the route's, not the feature's: navigation is the router's concern, and a
 * feature component that navigated itself could not be rendered anywhere else.
 */
function EntityViewsManagementPage() {
  const navigate = useNavigate();
  return (
    <ViewsManagementRoute
      onEditView={(entityTypeId) =>
        navigate({
          to: '/settings/entity-views/$entityTypeId/edit',
          params: { entityTypeId },
        })
      }
      onStartWizard={(entityTypeId, from) =>
        navigate({
          to: '/settings/entity-views/$entityTypeId/new',
          params: { entityTypeId },
          search: from ? { from } : {},
        })
      }
    />
  );
}
