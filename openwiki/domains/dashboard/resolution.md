---
type: Domain Topic
title: Dashboard resolution
description: How the Dashboard service chooses the dashboard a user sees, how enforcement flags restrict customization, and how a governing update is signalled.
status: draft
owners:
- media-platform
sources:
- id: dashboard-services
  title: backend/src/dashboard/domain/services.py
  resource: ../../../backend/src/dashboard/domain/services.py
- id: dashboard-models
  title: backend/src/dashboard/domain/models.py
  resource: ../../../backend/src/dashboard/domain/models.py
- id: dashboard-routes
  title: backend/src/dashboard/api/routes/dashboards.py
  resource: ../../../backend/src/dashboard/api/routes/dashboards.py
- id: dashboard-repository
  title: backend/src/dashboard/infra/repositories.py
  resource: ../../../backend/src/dashboard/infra/repositories.py
---

# Dashboard resolution

## Overview

Three kinds of dashboard can apply to a user: the user's own default personal dashboard, the
tenant standard, and the platform default. `GET /dashboards/active` returns exactly one of them,
together with the enforcement flags that apply and, for a personal dashboard, a signal that the
dashboard it was copied from has changed.

## Rules and behaviour

### Resolution chain

```mermaid
flowchart TD
    start[GET /dashboards/active] --> allow{User customization allowed?}
    allow -- yes --> agree{Pointer and shadow name the same dashboard?}
    allow -- no --> ts
    agree -- yes --> user[Serve the personal dashboard]
    agree -- no --> ts{Tenant standard exists and platform allows it?}
    ts -- yes --> tenant[Serve the tenant standard]
    ts -- no --> platform[Serve the platform default]
```

The diagram shows the order in which the service tests each tier and which test sends the
request to the next tier.

1. The request reads four records in one batch read: the user's default pointer, the default
   shadow, the tenant standard and the platform default.
2. The personal dashboard is served only when user customization is allowed, a pointer exists,
   a shadow exists and both name the same dashboard identifier. A shadow without a matching
   pointer is never served.
3. Otherwise the tenant standard is served when one exists and the platform default allows
   tenant standards.
4. Otherwise the platform default is served. When no platform default record exists, the
   service serves an empty dashboard with no widgets, version 1, and both flags set to `true`.

### Enforcement

| Flag | Stored on | Default | Effect when `false` |
|---|---|---|---|
| `allow_tenant_standard` | Platform default | `true` | Tenants cannot write or delete a tenant standard, and resolution skips an existing one. |
| `allow_user_customization` | Platform default | `true` | Users cannot create, update, delete or reset personal dashboards. |
| `allow_user_customization` | Tenant standard | `true` | The same restriction for the users of that tenant. |

User customization is allowed when the platform default permits it, or no platform default
exists, and the tenant standard permits it, or no tenant standard exists. The tenant standard's
flag counts even when the platform default forbids tenant standards, so a stored tenant standard
that resolution ignores can still lock its tenant's users out of customization.

When customization is not allowed, `POST /dashboards`, `PUT /dashboards/{id}`,
`DELETE /dashboards/{id}`, `POST /dashboards/{id}/set-default` and `POST /dashboards/reset`
return `FORBIDDEN`, and every item that `GET /dashboards` returns carries `readOnly: true`.
`POST /dashboards/{id}/dismiss-update` is not restricted.

### Response of the active dashboard

The response carries `dashboardId`, `name`, `description`, `widgets`, `layouts`, `source`,
`enforcement`, `governingUpdate`, `isDefault`, `version`, `createdAt` and `updatedAt`.

| Source tier | `dashboardId` | `name` and `description` | `isDefault` |
|---|---|---|---|
| `user` | The personal dashboard's identifier | The dashboard's own values | `true` |
| `tenant-standard` | `tenant-standard` | Empty | `false` |
| `platform-default` | `platform-default` | Empty | `false` |

`source` holds the tier name, `enforcement` holds `allowUserCustomization`, and `version` and the
timestamps come from the served record.

### Governing update

A personal dashboard created from a governing dashboard records that dashboard's tier, identifier
and version in its `source`. `GET /dashboards/active` sets `governingUpdate` for a served
personal dashboard when all of the following hold:

- `source.type` is `tenant-standard` or `platform-default`;
- the governing record still exists;
- its version is greater than `source.version`;
- its version is greater than the version stored by `dismiss-update`, if one is stored.

`governingUpdate` then holds `tier`, `currentVersion` and `copiedVersion`. A dashboard copied
from another personal dashboard (`source.type` of `copy`) never has a governing update. Dismissal
is recorded per dashboard with `POST /dashboards/{id}/dismiss-update`; see
[personal dashboards](personal-dashboards.md). A reset clears the dismissal.

## Interfaces

| Interface | Detail |
|---|---|
| `GET /dashboards/active` | Resolves the active dashboard; requires `dashboards:read`. |
| `GET /dashboards` | Lists personal dashboards and sets `readOnly` from the enforcement result. |

The routes are listed in [API](api.md).

## Errors

The resolution route raises no service-specific error. A write route that enforcement forbids
returns `FORBIDDEN` with the message `Dashboard customization is not permitted`.

## Related

- [Personal dashboards](personal-dashboards.md)
- [Governance](governance.md)
- [Overview](overview.md)
