---
type: Domain Overview
id: domain-dashboard
title: Dashboard
description: The Dashboard service stores personal dashboards and the tenant and platform dashboards that govern them, and resolves the dashboard each user sees.
status: draft
owners:
- media-platform
resource_refs:
- domain-layer:domain-dashboard
sources:
- id: backend-src-dashboard
  title: backend/src/dashboard
  resource: ../../../backend/src/dashboard
- id: dashboard-stack
  title: infra/stacks/dashboard_service_stack.py
  resource: ../../../infra/stacks/dashboard_service_stack.py
- id: dashboard-construct
  title: infra/constructs/domain/dashboard_service.py
  resource: ../../../infra/constructs/domain/dashboard_service.py
- id: route-permissions
  title: backend/src/auth/custom_authorizer/route_permissions.py
  resource: ../../../backend/src/auth/custom_authorizer/route_permissions.py
---

# Dashboard

## Purpose

The Dashboard service stores the home dashboards of Media Lake. A dashboard is a set of widgets
and a grid layout for three screen widths. Each user can keep personal dashboards, a tenant
administrator can publish a standard dashboard for the tenant, and a platform administrator
maintains a default dashboard and the catalog of widget types. For every request the service
resolves which of the three dashboards the user sees.

## Responsibilities

The service owns:

- personal dashboards, the pointer to each user's default dashboard, and copies of governing
  dashboards into personal ones;
- the tenant standard dashboard and the platform default dashboard, each with a version and a
  history of earlier versions;
- the widget definition catalog and the size rules it sets for each widget type;
- the enforcement flags that allow or forbid tenant standards and user customization;
- validation of widgets and layouts on every write;
- the realtime notification that tells a user's other devices to reload a dashboard.

It does not own:

| Concern | Owner |
|---|---|
| The data a widget displays: favorites, recent assets, collections, workflow runs, reviews | The service behind each widget; see [Assets](../assets/overview.md), [Collections](../collections/overview.md), [Pipelines](../pipelines/overview.md) and [Reviews](../reviews/overview.md) |
| Rendering widgets and the editing grid | The web application |
| WebSocket connections and channel delivery | [WebSocket transport](../websocket_transport/overview.md) |
| Granting the permissions the routes require | [Permissions](../permissions/overview.md) and [Auth](../auth/overview.md) |

## Key concepts

| Term | Meaning |
|---|---|
| Widget | One tile on a dashboard: an identifier, a widget type and an opaque `config` object. |
| Widget definition | A catalog record for a widget type: title, size bounds, configuration schema, availability and the permission needed to see its data. |
| Layout | The position and size of each widget on a 12-column grid, kept separately for the breakpoints `lg`, `md` and `sm`. |
| Personal dashboard | A dashboard that belongs to one user in one tenant. |
| Default pointer | The record that names a user's default personal dashboard. |
| Tenant standard | The one dashboard a tenant publishes for its users. |
| Platform default | The one dashboard the platform publishes for every tenant. |
| Governing dashboard | The tenant standard or the platform default, as the source a personal dashboard is copied from. |
| Source tier | The tier a resolved dashboard comes from: `user`, `tenant-standard` or `platform-default`. |
| Enforcement | Two flags that restrict what tenants and users may do; see [resolution](resolution.md). |
| Governing update | The signal that a governing dashboard has a newer version than the one a personal dashboard was copied from. |

## Architecture

```mermaid
flowchart LR
    web[Web application] --> gw[API Gateway /dashboards]
    gw --> auth[Custom authorizer]
    gw --> api[Dashboard API function]
    api --> table[(Dashboard table)]
    api --> bus{{Event bus}}
    bus --> ws[WebSocket transport]
    ws --> web
    seed[Seed custom resource] --> table
```

The diagram shows the web application calling one API function, the single table that stores all
records, the event bus that carries both domain events and realtime notifications, and the
deploy-time seed that writes the platform default and the widget definitions.

One Lambda function serves every route under `/dashboards`. The service has no queue, stream or
scheduled worker. A custom resource seeds the platform default and the widget definitions when
the stack deploys. See [architecture](architecture.md).

## Data model

All records live in one DynamoDB table. Personal records sit in a partition per tenant and user,
tenant records in a partition per tenant, and platform records in one shared partition.

```mermaid
erDiagram
    USER ||--o{ PERSONAL_DASHBOARD : owns
    USER ||--o| DEFAULT_POINTER : has
    DEFAULT_POINTER ||--o| DEFAULT_SHADOW : "is mirrored by"
    DEFAULT_POINTER }o--|| PERSONAL_DASHBOARD : "names"
    TENANT ||--o| TENANT_STANDARD : publishes
    TENANT_STANDARD ||--o{ TENANT_STANDARD_HISTORY : "is preceded by"
    PLATFORM ||--o| PLATFORM_DEFAULT : publishes
    PLATFORM_DEFAULT ||--o{ PLATFORM_DEFAULT_HISTORY : "is preceded by"
    PLATFORM ||--o{ WIDGET_DEFINITION : catalogs
    PERSONAL_DASHBOARD }o--o| TENANT_STANDARD : "is copied from"
    PERSONAL_DASHBOARD }o--o| PLATFORM_DEFAULT : "is copied from"
```

The diagram shows which records belong to a user, a tenant and the platform, and which records
point at others.

| Record | Partition key | Sort key |
|---|---|---|
| Personal dashboard | `TENANT#{tenantId}#USER#{userId}` | `DASHBOARD#{dashboardId}` |
| Default pointer | `TENANT#{tenantId}#USER#{userId}` | `DEFAULT` |
| Default shadow | `TENANT#{tenantId}#USER#{userId}` | `DEFAULT#DASHBOARD` |
| Tenant standard | `TENANT#{tenantId}` | `DASHBOARD#standard` |
| Tenant standard history | `TENANT#{tenantId}` | `DASHBOARD#standard#v{version}` |
| Platform default | `PLATFORM` | `DASHBOARD#default` |
| Platform default history | `PLATFORM` | `DASHBOARD#default#v{version}` |
| Widget definition | `PLATFORM` | `WIDGETDEF#{widgetType}` |

Dashboard identifiers are generated UUIDs. Business attributes are stored in snake_case and
returned in camelCase; the `config` object of a widget is returned unchanged. The default
shadow is a copy of the default personal dashboard, kept so that resolution reads the pointer
and the content with one batch read. Every write that can change the pointer or the default
dashboard updates both in one transaction. The table has no secondary index and no time to live;
the service deletes only a personal dashboard (with its pointer and shadow when it is the
default), the tenant standard, and history beyond the newest five versions of a governing dashboard. See [personal dashboards](personal-dashboards.md) and
[governance](governance.md).

## Interfaces

| Interface | Reference |
|---|---|
| HTTP API, `/dashboards` | [API](api.md) |
| Domain events and the realtime notification | [Events](events.md) |
| Resolution of the active dashboard | [Resolution](resolution.md) |
| Personal dashboards, default pointer, reset | [Personal dashboards](personal-dashboards.md) |
| Tenant standard, platform default, seed | [Governance](governance.md) |
| Widget definitions and layout validation | [Layouts](layouts.md) |
| Permissions | `backend/src/auth/custom_authorizer/route_permissions.py` |

| Routes | Permission |
|---|---|
| `GET /dashboards`, `GET /dashboards/{id}`, `GET /dashboards/active`, `GET /dashboards/widgets/definitions`, and the `GET` routes of `tenant-standard` and `platform-default` | `dashboards:read` |
| `POST /dashboards` | `dashboards:create` |
| `PUT /dashboards/{id}`, `POST /dashboards/{id}/set-default`, `POST /dashboards/{id}/dismiss-update`, `POST /dashboards/reset` | `dashboards:update` |
| `DELETE /dashboards/{id}` | `dashboards:delete` |
| `PUT` and `DELETE /dashboards/tenant-standard` | `dashboards:manage` |
| `PUT /dashboards/platform-default`, `PUT /dashboards/widgets/definitions/{type}` | `platform.dashboards:manage` |
| `GET` `/dashboards/health` | `platform.observability:read` |

The error codes of the service are `INVALID_LAYOUT`, `MAX_WIDGETS_EXCEEDED`,
`MAX_DASHBOARDS_EXCEEDED` and `VERSION_CONFLICT`, together with the shared codes `NOT_FOUND`,
`FORBIDDEN`, `CONFLICT` and `VALIDATION_ERROR`. The shared catalog is
`layers/shared-utilities/python/shared_utilities/exceptions.py`. Each topic page lists the
conditions that raise them.

## Configuration

The service has no deploy-time configuration block and no runtime configuration key. Its
behaviour is set by data:

The table gives stored attribute names. Responses return them in camelCase, and requests accept
either spelling.

| Setting | Where it lives | Effect |
|---|---|---|
| `enforcement.allow_tenant_standard` | Platform default | When `false`, tenants cannot write a tenant standard and resolution ignores an existing one. |
| `enforcement.allow_user_customization` | Platform default and tenant standard | When `false` in either, users cannot create, change, delete or reset personal dashboards. |
| Widget definitions | `WIDGETDEF#` records | Set the size bounds that layout validation enforces and the widgets a user can add. |

The function reads the table name from `DASHBOARD_TABLE_NAME`. The seed file
`infra/custom_resources/seed_dashboard/definitions.json` supplies the initial platform default
and widget definitions; see [governance](governance.md).

## Dependencies

| Calls | For |
|---|---|
| DynamoDB | Every record. |
| EventBridge | Publishing domain events and realtime notifications on the shared event bus. |

| Called by | For |
|---|---|
| The web application | Resolving and editing dashboards. |
| [WebSocket transport](../websocket_transport/overview.md) | Receiving realtime notifications and authorizing the `dashboard:user:{userId}` channel. |
| The custom authorizer | Mapping each route to its permission. |

## Security and tenancy

- Personal records are keyed by tenant and user, and every personal read and write uses the
  caller's own tenant and user from the request context. A user cannot address another user's
  dashboard.
- The tenant standard is keyed by the caller's tenant. The platform default and the widget
  definitions are shared by every tenant and are writable only with `platform.dashboards:manage`,
  which the two write routes check again in the handler. A tenant `*:*` grant does not satisfy
  a `platform.` permission.
- A widget definition can name a data source permission. The catalog route omits a definition
  whose permission the caller lacks.
- The table is encrypted at rest with an AWS managed key, bills on demand, and has point-in-time
  recovery with a 30-day window. The function has read and write access to this table and permission to put events on
  the shared bus; the seed function has read and write access to the table.
- The realtime channel `dashboard:user:{userId}` accepts a subscription only from the connection
  whose authenticated user is that user. Its payload holds the dashboard identifier and the
  action and no dashboard content.

## Limits

| Limit | Value | Reference |
|---|---|---|
| Personal dashboards per user | 100 | [Layouts](layouts.md) |
| Widgets per dashboard | 20 | [Layouts](layouts.md) |
| Widget `config`, serialized | 4,096 bytes | [Layouts](layouts.md) |
| Widgets and layouts of one dashboard, serialized | 32,768 bytes | [Layouts](layouts.md) |
| Dashboard name | 255 characters | [Personal dashboards](personal-dashboards.md) |
| Dashboard description | 1,000 characters | [Personal dashboards](personal-dashboards.md) |
| Page size of the dashboard list | 1 to 100, default 20 | [Personal dashboards](personal-dashboards.md) |
| Versions kept in history, per governing dashboard | 5 | [Governance](governance.md) |

## Operations

- The function emits the count metrics `DashboardCreated`, `DashboardUpdated`,
  `DashboardDeleted`, `DashboardReset`, `TenantStandardUpdated`, `TenantStandardRemoved`,
  `PlatformDefaultUpdated` and `WidgetDefinitionUpdated`.
- `GET` `/dashboards/health` runs a dependency check against the dashboard table and reports the
  result to platform operators.
- The seed function logs to `/aws/lambda/{prefix}-{environment}-dashboard-seed` and runs for at
  most five minutes.
- The service defines no alarm of its own.

## Related

- [Resolution](resolution.md)
- [Personal dashboards](personal-dashboards.md)
- [Governance](governance.md)
- [Layouts](layouts.md)
- [API](api.md)
- [Events](events.md)
- [Architecture](architecture.md)
- [Domain layering](../../concepts/domain-layering.md)
- [API runtime](../../concepts/api-runtime.md)
- [Tenancy](../../concepts/tenancy.md)
