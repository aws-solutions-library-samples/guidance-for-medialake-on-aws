import { createFileRoute, useNavigate } from '@tanstack/react-router';
import { QueryErrorResetBoundary } from '@tanstack/react-query';
import { FeatureErrorBoundary } from '@/shared/components/errors';
import { WizardRoute } from '@/features/entity-view-builder';

export const Route = createFileRoute('/_layout/settings/entity-views/$entityTypeId/new')({
  component: EntityViewWizardPage,
  validateSearch: (search: Record<string, unknown>): { from?: 'schema-builder' | 'clone' } => ({
    from:
      search.from === 'schema-builder' || search.from === 'clone'
        ? (search.from as 'schema-builder' | 'clone')
        : undefined,
  }),
});

/**
 * The guided-creation wizard, mounted inside the app shell.
 *
 * Bound to a TYPE by the path, deliberately: the wizard's promise is a view for a specific type,
 * and a wizard reached without one would have to open with a type picker that duplicates the
 * management surface's own list. Both entry points (a row's create action, and the
 * Schema Builder hand-off) already know which type they mean.
 *
 * `?from=` carries the entry-point provenance the wizard bar shows:
 * `schema-builder` for the Schema Builder hand-off, `clone` for the template-clone-with-guided-setup
 * door. Validated to those two literals rather than passed through: the value is rendered as
 * a sentence about where the author came from, and an unvalidated search param would let a
 * link claim any provenance it liked.
 *
 * The gate (tenant feature flag AND `entity-views:create`) lives in the feature component,
 * matching the sibling routes: only the component can render the two different refusals a
 * disabled feature and a missing grant deserve, and `beforeLoad` would have to pick one.
 *
 * Navigation is the route's, not the feature's — the wizard lands the author in the editor
 * on the draft it created, and a feature component that navigated itself could not be
 * rendered anywhere else.
 */
function EntityViewWizardPage() {
  const { entityTypeId } = Route.useParams();
  const { from } = Route.useSearch();
  const navigate = useNavigate();

  return (
    <QueryErrorResetBoundary>
      {({ reset }) => (
        <FeatureErrorBoundary feature="EntityViewWizard" onReset={reset}>
          <WizardRoute
            entityTypeId={entityTypeId}
            handoff={from}
            onOpenEditor={(type) =>
              navigate({
                to: '/settings/entity-views/$entityTypeId/edit',
                params: { entityTypeId: type },
              })
            }
            onExit={() => navigate({ to: '/settings/entity-views' })}
          />
        </FeatureErrorBoundary>
      )}
    </QueryErrorResetBoundary>
  );
}
