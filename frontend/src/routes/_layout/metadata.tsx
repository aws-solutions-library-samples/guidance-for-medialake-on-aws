import { createFileRoute, Outlet } from '@tanstack/react-router';

export const Route = createFileRoute('/_layout/metadata')({
  component: MetadataLayout,
});

/**
 * Layout for the `/metadata` tree (entities + schema).
 *
 * It deliberately carries NO permission gate. It used to require
 * `read`/`Setting`, which denied the whole subtree — entities included — to any
 * role without a Setting capability. A `Viewers` user holding `entities:list` +
 * `entities:read` got "You don't have permission to view this Setting" on
 * `/metadata/entities` and its detail route, made zero entity API calls, and lost
 * Entities from the nav, while the SAME token was served HTTP 200 with the full
 * entity (including its location) by the API. The UI was stricter than the
 * server and than the documented RBAC matrix.
 *
 * Subtree-wide gates are the wrong shape here: `/metadata` hosts two independent
 * subjects, so one subject cannot speak for both. Every child declares its own —
 * the schema routes already gate on `Schema`, the entity routes on `Entity` — and
 * that is where a gate belongs, next to the thing it protects.
 */
function MetadataLayout() {
  return <Outlet />;
}
