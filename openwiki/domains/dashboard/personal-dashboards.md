---
type: Domain Topic
title: Personal dashboards
description: How users create, change, copy, reset and delete personal dashboards, and how the default dashboard pointer and its shadow stay consistent.
status: draft
owners:
- media-platform
sources:
- id: dashboard-routes
  title: backend/src/dashboard/api/routes/dashboards.py
  resource: ../../../backend/src/dashboard/api/routes/dashboards.py
- id: dashboard-repository
  title: backend/src/dashboard/infra/repositories.py
  resource: ../../../backend/src/dashboard/infra/repositories.py
- id: dashboard-services
  title: backend/src/dashboard/domain/services.py
  resource: ../../../backend/src/dashboard/domain/services.py
- id: dashboard-models
  title: backend/src/dashboard/domain/models.py
  resource: ../../../backend/src/dashboard/domain/models.py
- id: dashboard-realtime
  title: backend/src/dashboard/domain/realtime.py
  resource: ../../../backend/src/dashboard/domain/realtime.py
- id: route-permissions
  title: backend/src/auth/custom_authorizer/route_permissions.py
  resource: ../../../backend/src/auth/custom_authorizer/route_permissions.py
---

# Personal dashboards

## Overview

A personal dashboard belongs to one user in one tenant. A user can keep up to 100 of them and
marks at most one as the default. The default is the dashboard that
[resolution](resolution.md) serves in place of the tenant standard or the platform default.

## Rules and behaviour

### Record

A personal dashboard stores `dashboard_id`, `tenant_id`, `user_id`, `name`, `description`,
`widgets`, `layouts`, an optional `source`, an optional `dismissed_governing_version`, a
`version` that starts at 1, and `created_at` and `updated_at`. Whether it is the default is never
stored on the dashboard; responses compute `isDefault` from the pointer.

`source` records where the content was copied from:

| `source.type` | `source.id` | `source.version` |
|---|---|---|
| `tenant-standard` | The tenant identifier | The tenant standard's version at copy time |
| `platform-default` | `platform-default` | The platform default's version at copy time |
| `copy` | The identifier of the personal dashboard that was copied | That dashboard's version at copy time |

### Listing and reading

`GET /dashboards` returns the caller's dashboards ordered by dashboard identifier, with
cursor pagination. `pageSize` is 1 to 100 and defaults to 20; `cursor` is the opaque value from
the previous page. Each item carries `isDefault` and, when customization is forbidden,
`readOnly: true`. `GET /dashboards/{id}` returns one dashboard or `NOT_FOUND`.

### Creating

`POST /dashboards` accepts `name` (default `My Dashboard`, at most 255 characters),
`description` (at most 1,000 characters), `copyFrom`, `widgets`, `layouts` and `setDefault`.

1. The route rejects the request with `FORBIDDEN` when customization is not allowed, and with
   `MAX_DASHBOARDS_EXCEEDED` when the user already has 100 dashboards.
2. When `copyFrom` is `tenant-standard` or `platform-default`, the dashboard copies that
   governing dashboard's widgets and layouts and records the `source`. The route returns
   `NOT_FOUND` when that governing dashboard does not exist.
3. When `copyFrom` is another value, it is read as a personal dashboard identifier of the
   caller. The new dashboard copies its widgets and layouts and records a `copy` source. The
   route returns `NOT_FOUND` when the identifier does not exist.
4. Without `copyFrom`, the dashboard takes `widgets` and `layouts` from the request, and an
   absent value is empty. A request that sets `copyFrom` ignores `widgets` and `layouts`.
5. The widgets and layouts are validated; see [layouts](layouts.md).
6. The dashboard is written. When `setDefault` is `true` and the user has no pointer, the
   dashboard, the pointer and the shadow are created in one transaction whose pointer write
   requires that no pointer exists; a request that loses a race with another creation returns
   `CONFLICT`. When `setDefault` is `true` and a pointer exists, the dashboard is written and
   then the pointer moves to it.
7. The route publishes `DashboardCreated` and returns `201`.

A new dashboard is not the default unless `setDefault` is `true`.

### Updating

`PUT /dashboards/{id}` requires `version`, the version the caller read. It accepts `name`,
`description`, `widgets` and `layouts`; an absent field keeps its stored value. When either
`widgets` or `layouts` is present, the pair is validated as the stored value of the absent one
combined with the supplied one.

The write succeeds only when the stored version equals `version`, and it stores `version + 1`.
A mismatch returns `VERSION_CONFLICT`. When the dashboard is the default, the same transaction
refreshes the shadow. After the write the route:

- publishes `DashboardLayoutUpdated` with action `save` and the realtime notification;
- publishes `WidgetAdded` for each widget identifier that is new and `WidgetRemoved` for each
  that is gone. A widget that keeps its identifier and changes type or configuration produces no
  widget event.

A request that changes only the name still publishes `DashboardLayoutUpdated`.

### Default pointer

`POST /dashboards/{id}/set-default` returns `NOT_FOUND` for an unknown dashboard. Otherwise it
writes the pointer and the shadow in one transaction that also checks that the dashboard is still
at the version it read, then publishes `DashboardLayoutUpdated` with action `set-default` and the
realtime notification. The route returns the dashboard with `isDefault: true`.

Each transaction that depends on the pointer re-reads it and retries up to three times when the
pointer moves between the read and the commit. A transaction that still fails after three
attempts raises the underlying error.

### Deleting

`DELETE /dashboards/{id}` returns `204`. When the dashboard is the default, the dashboard, the
pointer and the shadow are deleted in one transaction, and resolution falls back to the tenant
standard or the platform default. The route returns `NOT_FOUND` when the dashboard does not
exist, and publishes `DashboardDeleted`. Deleting the last dashboard is allowed.

### Reset

`POST /dashboards/reset` replaces the content of the user's default dashboard with the governing
dashboard that resolution would serve without a personal tier: the tenant standard when the
platform allows it and one exists, otherwise the platform default.

- The route returns `VALIDATION_ERROR` when the user has no pointer, and `NOT_FOUND` when the
  pointed dashboard is missing.
- The dashboard keeps its identifier, name and description. Its widgets, layouts and `source`
  take the governing values, and a stored dismissal is removed.
- The write is conditioned on the version that was read and increments it; a mismatch returns
  `VERSION_CONFLICT`.
- The copied content is not validated again.
- The route publishes `DashboardLayoutUpdated` with action `reset` and the realtime notification,
  and returns the dashboard.

### Dismissing a governing update

`POST /dashboards/{id}/dismiss-update` stores the current version of the dashboard's governing
source as `dismissed_governing_version`, and returns `204`.

- The route returns `NOT_FOUND` for an unknown dashboard.
- The route returns `VALIDATION_ERROR` when the dashboard's source is not `tenant-standard` or
  `platform-default`, and when that governing dashboard has been deleted.
- The write changes neither `version` nor `updated_at`, so it never conflicts with an edit from
  another session. When the dashboard is the default, the shadow is updated in the same
  transaction.

## States and transitions

```mermaid
stateDiagram-v2
    [*] --> NoDefault
    NoDefault --> HasDefault: create with setDefault, or set-default
    HasDefault --> HasDefault: set-default on another dashboard
    HasDefault --> NoDefault: delete the default dashboard
```

The diagram shows the two states of a user's default pointer. A user with no default sees the
governing dashboards; a user with a default sees that personal dashboard when customization is
allowed.

| Transition | Records written in one transaction |
|---|---|
| Create with `setDefault`, no pointer | Dashboard, pointer, shadow |
| `set-default` | Pointer, shadow, with a version check on the dashboard |
| Update of the default | Dashboard, shadow, with a check that the pointer still names it |
| Dismiss on the default | Dashboard, shadow, with the same pointer check |
| Delete of the default | Dashboard, pointer, shadow |

## Interfaces

The routes of this topic are `GET` and `POST /dashboards`, `GET`, `PUT` and `DELETE
/dashboards/{id}`, `POST /dashboards/{id}/set-default`, `POST /dashboards/{id}/dismiss-update`
and `POST /dashboards/reset`; see [API](api.md). The events are `DashboardCreated`,
`DashboardDeleted`, `DashboardLayoutUpdated`, `WidgetAdded` and `WidgetRemoved`, and the
realtime notification; see [events](events.md).

## Errors

| Code | Status | Condition |
|---|---|---|
| `FORBIDDEN` | 403 | Customization is not allowed for the caller. |
| `NOT_FOUND` | 404 | The dashboard, or the governing dashboard named by `copyFrom`, does not exist. |
| `MAX_DASHBOARDS_EXCEEDED` | 400 | The user already has 100 dashboards. |
| `INVALID_LAYOUT`, `MAX_WIDGETS_EXCEEDED` | 400 | Validation failed; see [layouts](layouts.md). |
| `VERSION_CONFLICT` | 409 | An update or reset found a different stored version. |
| `CONFLICT` | 409 | A creation with `setDefault` lost a race for the first pointer. |
| `VALIDATION_ERROR` | 400 | A request body is malformed, a reset has no default dashboard, or a dismissal has no governing source. |

## Limits

| Limit | Value |
|---|---|
| Dashboards per user | 100 |
| Name | 255 characters |
| Description | 1,000 characters |
| Page size | 1 to 100, default 20 |
| Retries of a pointer transaction | 3 |

## Related

- [Resolution](resolution.md)
- [Layouts](layouts.md)
- [Governance](governance.md)
- [Overview](overview.md)
