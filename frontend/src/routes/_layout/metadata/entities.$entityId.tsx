/**
 * Entity detail route — always the view renderer.
 *
 * This route used to be a flag gate: `entityViews` ON rendered
 * `EntityViewRoute`, OFF rendered the legacy screen. The flag has been retired
 * here because the designed entity page IS the product now, and the gate had a
 * failure mode worth recording: `featureFlags.entityViews` defaults to `false`
 * and tenant provisioning never set it, so a deployment that had the feature
 * installed, hydrated and resolving correctly still served the legacy screen —
 * indistinguishable, from the outside, from a broken deploy.
 *
 * "If available" is still honoured, but one rung lower where it belongs:
 * `EntityViewRoute` resolves the resolution ladder and mounts the Generic Fallback
 * View itself when no definition exists for the type (`rung === 'fallback'`).
 * Availability is a property of the entity type, not of a tenant toggle.
 *
 * `LegacyEntityDetail` still lives in `features/entities` because it kept a
 * caller through that change — it IS the Generic Fallback View the renderer
 * mounts on the resolution sentinel — but it is no longer
 * selected here.
 *
 * `?panel=origin|activity&activity={id}` is the Provenance & activity panel's state
 * in the URL so Copy link reproduces what the reader sees.
 */

import { createFileRoute, useNavigate } from '@tanstack/react-router';
import { z } from 'zod';
import { RequirePermission } from '@/authorization';
import { EntityViewRoute } from '@/features/entities';

const entitySearchSchema = z.object({
  panel: z.enum(['origin', 'activity']).optional().catch(undefined),
  activity: z.string().max(300).optional().catch(undefined),
});

export const Route = createFileRoute('/_layout/metadata/entities/$entityId')({
  validateSearch: entitySearchSchema,
  component: RouteComponent,
});

function RouteComponent() {
  const { entityId } = Route.useParams();
  const search = Route.useSearch();
  const navigate = useNavigate({ from: Route.fullPath });
  // Gated on the subject it actually shows. The `/metadata` layout used to gate the
  // whole subtree on `Setting`, which locked read-only roles out of entities entirely
  // while the API served them the entity happily.
  return (
    <RequirePermission action="read" subject="Entity">
      <EntityViewRoute
        entityId={entityId}
        onDesignPage={(entityTypeId) =>
          void navigate({
            to: '/settings/entity-views/$entityTypeId/new',
            params: { entityTypeId },
          })
        }
        panelState={{
          panel: search.panel ?? null,
          activity: search.activity ?? null,
          onChange: ({ panel, activity }) =>
            void navigate({
              search: (prev) => ({
                ...prev,
                panel: panel ?? undefined,
                activity: panel ? (activity ?? undefined) : undefined,
              }),
              replace: true,
            }),
        }}
      />
    </RequirePermission>
  );
}
