---
type: Domain Topic
title: Dashboard governance
description: How the tenant standard and the platform default dashboards are written, versioned and seeded, and how their history is kept.
status: draft
owners:
- media-platform
sources:
- id: dashboard-governance-routes
  title: backend/src/dashboard/api/routes/governance.py
  resource: ../../../backend/src/dashboard/api/routes/governance.py
- id: dashboard-repository
  title: backend/src/dashboard/infra/repositories.py
  resource: ../../../backend/src/dashboard/infra/repositories.py
- id: dashboard-models
  title: backend/src/dashboard/domain/models.py
  resource: ../../../backend/src/dashboard/domain/models.py
- id: dashboard-construct
  title: infra/constructs/domain/dashboard_service.py
  resource: ../../../infra/constructs/domain/dashboard_service.py
- id: seed-handler
  title: infra/custom_resources/seed_dashboard/handler.py
  resource: ../../../infra/custom_resources/seed_dashboard/handler.py
- id: seed-definitions
  title: infra/custom_resources/seed_dashboard/definitions.json
  resource: ../../../infra/custom_resources/seed_dashboard/definitions.json
- id: route-permissions
  title: backend/src/auth/custom_authorizer/route_permissions.py
  resource: ../../../backend/src/auth/custom_authorizer/route_permissions.py
---

# Dashboard governance

## Overview

Two governing dashboards sit above the personal ones. The tenant standard is one dashboard per
tenant that a tenant administrator writes. The platform default is one dashboard for the whole
platform that a platform administrator writes and that a deploy-time seed creates. Both carry a
version, enforcement flags and a history of earlier versions.

## Rules and behaviour

### Records

The table gives stored attribute names. Responses return them in camelCase, and requests accept
either spelling.

| Field | Tenant standard | Platform default |
|---|---|---|
| `widgets`, `layouts` | Yes | Yes |
| `enforcement` | `allow_user_customization` | `allow_tenant_standard`, `allow_user_customization` |
| `version` | Starts at 1 | Starts at 1 |
| `last_modified_via` | `api` for a write through the API | `api` for a write through the API, `seed` for a seed write |
| `created_by` | The user of the latest write | Not stored |
| `tenant_id` | The tenant | Not stored |
| `created_at`, `updated_at` | Yes | Yes |

Enforcement flags default to `true` when a request omits them. Widgets and layouts are validated
as for personal dashboards; see [layouts](layouts.md).

### Reading

`GET /dashboards/tenant-standard` returns the record, or `null` data when the tenant has none,
because a tenant without a standard is the normal state. `GET /dashboards/platform-default`
returns the record, or `NOT_FOUND` when none exists. Both need only `dashboards:read`, as do the two `versions` routes.
`GET /dashboards/tenant-standard/versions` and `GET /dashboards/platform-default/versions` return
`{ "items": [...] }` with the stored history records, newest first, at most five. The history
holds earlier versions only; the current version is the record itself.

### Writing

`PUT /dashboards/tenant-standard` and `PUT /dashboards/platform-default` take `widgets`,
`layouts`, `enforcement` and `version`.

- A `version` of 0 or an absent `version` creates the record at version 1. When the record
  exists, the request returns `VERSION_CONFLICT`.
- A positive `version` updates the record, and it must equal the stored version. The record is
  stored at `version + 1`. A mismatch, or a record that does not exist, returns
  `VERSION_CONFLICT`.
- An update writes the new record and a snapshot of the previous record under
  `DASHBOARD#standard#v{n}` or `DASHBOARD#default#v{n}` in one transaction conditioned on the
  stored version, so a request that returns `VERSION_CONFLICT` leaves the history unchanged.
- After a write, history beyond the five highest versions is deleted.
- `PUT /dashboards/tenant-standard` returns `FORBIDDEN` when the platform default sets
  `allow_tenant_standard` to `false`.
- `PUT /dashboards/platform-default` returns `FORBIDDEN` unless the caller holds
  `platform.dashboards:manage`. The handler checks the permission in addition to the route
  permission.

A successful write publishes `TenantStandardUpdated` or `PlatformDefaultUpdated` and returns the
stored record. A create sets `created_at`. An update stores the request's content as a whole new
item, and the request carries no `created_at`, so an updated record has no `created_at`. Each
history record is a copy of the replaced record with `snapshot_version` and `snapshot_at`.

### Deleting the tenant standard

`DELETE /dashboards/tenant-standard` removes the tenant standard and returns `204`. There is no
route that deletes the platform default.

- The route returns `FORBIDDEN` when the platform default forbids tenant standards.
- The optional query parameter `expectedVersion` makes the delete refuse a version the caller has
  not seen. A value that is not an integer returns `VALIDATION_ERROR`.
- The route returns `NOT_FOUND` when no tenant standard exists.
- The delete and the history snapshot of the removed version are one transaction conditioned on
  the stored version, so a concurrent update is never erased without its content in history. A
  stale `expectedVersion` or a concurrent update returns `VERSION_CONFLICT`.
- The route publishes `TenantStandardRemoved` with the last version.

Personal dashboards copied from the tenant standard keep their content and their `source`. When a
tenant standard has been deleted, the dismissal route returns `VALIDATION_ERROR` and the
governing-update check reports no update.

### Seed

The `DashboardService` construct deploys a custom resource that runs the seed function on stack
create and update. The resource carries a hash of `definitions.json`, so a change to the file
triggers a run. The function loads `definitions.json` and applies it to the platform default and
to each widget definition separately.

| Existing record | Seed behaviour |
|---|---|
| None | Create it with `last_modified_via` set to `seed` and a hash of the seed. |
| `last_modified_via` is `seed` and the stored hash equals the seed hash | No change. |
| `last_modified_via` is `seed` and the hash differs | Replace it. For the platform default the previous version is snapshotted, the version increases by one, and history is pruned to five. |
| `last_modified_via` is `api` | Skip it, unless the `force` key of `definitions.json` is `true`. |

The `force` key is `false`. A forced run replaces an API-written record. Deleting the custom resource does
not remove the seeded records; the table's own removal policy decides whether the records survive
a stack delete.

The seeded platform default has five widgets, in this order: `favorites`, `recent-assets`,
`workflow-status`, `my-collections` and `shared-collections`, with layouts for `lg`, `md` and
`sm`, and both enforcement flags `true`. The seeded widget definitions are listed in
[layouts](layouts.md).

## Interfaces

| Route | Permission |
|---|---|
| `GET /dashboards/tenant-standard`, `GET /dashboards/tenant-standard/versions` | `dashboards:read` |
| `PUT /dashboards/tenant-standard`, `DELETE /dashboards/tenant-standard` | `dashboards:manage` |
| `GET /dashboards/platform-default`, `GET /dashboards/platform-default/versions` | `dashboards:read` |
| `PUT /dashboards/platform-default` | `platform.dashboards:manage` |

See [API](api.md) for the request and response shapes and [events](events.md) for the events.

## Errors

| Code | Status | Condition |
|---|---|---|
| `NOT_FOUND` | 404 | A read or delete finds no record. |
| `FORBIDDEN` | 403 | The platform forbids tenant standards, or the caller lacks `platform.dashboards:manage`. |
| `VERSION_CONFLICT` | 409 | The supplied version differs from the stored version, a create finds a record, or an update finds none. |
| `INVALID_LAYOUT`, `MAX_WIDGETS_EXCEEDED` | 400 | Validation failed; see [layouts](layouts.md). |
| `VALIDATION_ERROR` | 400 | `expectedVersion` is not an integer, or the body is malformed. |

## Limits

| Limit | Value |
|---|---|
| Versions kept in history | 5 per governing dashboard |
| Tenant standards per tenant | 1 |
| Platform defaults | 1 |
| Seed function run time | 5 minutes |

## Related

- [Resolution](resolution.md)
- [Personal dashboards](personal-dashboards.md)
- [Layouts](layouts.md)
- [Overview](overview.md)
