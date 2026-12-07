/**
 * `/settings/art-credits` — every licensed image this tenant displays.
 *
 * A tenant-administration surface: it answers "what licensed material are we
 * showing, under what terms, and where does the credit point?" across entities and
 * collections, which is an operator question about the tenant rather than something
 * attached to any one record. The per-image credit popover on the art itself is what
 * serves a viewer looking at a specific image; this is the register behind it.
 *
 * ## Why it is not under `/platform`
 *
 * It was, and that made the UI stricter than the API. `_layout/platform.tsx` wraps
 * its whole subtree in `manage`/`Platform`, so an **Editor** — the role that
 * actually curates key art and cover art — and a **Viewer** both got "Access
 * Denied", while the very same tokens were served HTTP 200 by
 * `GET /entities/art-credits` and `GET /collections/art-credits`. Those are gated on
 * `entities:read` / `collections:read`, because attribution is an obligation to
 * DISPLAY, not a secret.
 *
 * The platform umbrella is deliberately left intact — `users`, `delegation` and
 * `tenant-config` carry no gate of their own and depend on it — so the page moved to
 * a tree that has no umbrella and declares its own gate instead.
 * `_layout/settings.tsx` is that tree, and its module comment says why: settings
 * authorization is per-resource, and an umbrella `settings:read` over-blocked
 * relative to the backend because no system permission set grants it.
 *
 * ## Why `read` / `Entity`
 *
 * `RequirePermission` takes one subject, and this register has two sources. `Entity`
 * is the narrower, always-present one: every permission set granting
 * `collections:read` also grants `entities:read`, and the page degrades honestly on
 * its own when a source is unreadable — it renders the readable half and names the
 * missing one rather than reporting an empty register. So gating on `Entity` never
 * hides a register the caller could have populated.
 */

import { QueryErrorResetBoundary } from '@tanstack/react-query';
import { createFileRoute } from '@tanstack/react-router';

import { RequirePermission } from '@/authorization';
import { ArtCreditsTable } from '@/features/platform/art-credits';
import { FeatureErrorBoundary } from '@/shared/components/errors';

export const Route = createFileRoute('/_layout/settings/art-credits')({
  component: RouteComponent,
});

function RouteComponent() {
  return (
    <RequirePermission action="read" subject="Entity">
      <QueryErrorResetBoundary>
        {({ reset }) => (
          <FeatureErrorBoundary feature="ArtCredits" onReset={reset}>
            <ArtCreditsTable />
          </FeatureErrorBoundary>
        )}
      </QueryErrorResetBoundary>
    </RequirePermission>
  );
}
