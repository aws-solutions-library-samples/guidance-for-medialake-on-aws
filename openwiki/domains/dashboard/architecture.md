---
type: Domain Reference
title: Dashboard architecture
description: The components of the Dashboard service, the store it uses, how it is deployed, and code-derived structural facts.
status: draft
owners:
- media-platform
resource_refs:
- domain-layer:domain-dashboard
sources:
- id: dashboard-stack
  title: infra/stacks/dashboard_service_stack.py
  resource: ../../../infra/stacks/dashboard_service_stack.py
- id: dashboard-construct
  title: infra/constructs/domain/dashboard_service.py
  resource: ../../../infra/constructs/domain/dashboard_service.py
- id: dashboard-handler
  title: backend/src/dashboard/api/handler.py
  resource: ../../../backend/src/dashboard/api/handler.py
- id: dashboard-repository
  title: backend/src/dashboard/infra/repositories.py
  resource: ../../../backend/src/dashboard/infra/repositories.py
- id: dashboard-layer
  title: layers/domain-dashboard/pyproject.toml
  resource: ../../../layers/domain-dashboard/pyproject.toml
- id: seed-handler
  title: infra/custom_resources/seed_dashboard/handler.py
  resource: ../../../infra/custom_resources/seed_dashboard/handler.py
provenance:
  extracted:
  - '18 HTTP route(s) parsed from @app.<verb>() decorators (verb+path).'
  - '8 event class(es) defined in domain/events.py; 8 class(es) confirmed emitted via a direct publish_event(Class(...)) call.'
  - 'Emission mechanisms detected: direct_publish_event_class.'
  - 'DynamoDB table_name values declared in the service stack: DynamoConst.DASHBOARD_TABLE, self._dashboard_table.table_name.'
  inferred:
  - The components, triggers and stores of the Dashboard service.
---

# Dashboard architecture

## Components

```mermaid
flowchart LR
    client[API clients] --> gw[API Gateway]
    gw --> api[Dashboard API function]
    api --> table[(Dashboard table)]
    api --> bus{{Event bus}}
    bus --> fan[Realtime fan-out]
    stack[Stack deploy] --> seedcr[Seed custom resource]
    seedcr --> seedfn[Seed function]
    seedfn --> table
```

The diagram shows the API function with its table and event bus, the realtime fan-out that
receives notifications from the bus, and the seed function that the stack runs at deploy time.

`DashboardServiceStack` deploys the service. It creates the dashboard table, looks up the shared
REST API, the authorizer and the `dashboard` domain layer from SSM, and creates the
`DashboardService` construct.

| Component | Role |
|---|---|
| Dashboard API function | Serves every route under `/dashboards` from `backend/src/dashboard/api/`, behind the shared authorizer. A `/dashboards/health` route reports the table's reachability. |
| Domain layer `domain-dashboard` | Packages `backend/src/dashboard/domain` and `backend/src/dashboard/infra` as the `domain` and `infra` modules that the function imports. |
| Dashboard table | The only store; see the table below. |
| Seed function and custom resource | Write the platform default and the widget definitions on stack create and update. |

The function has no queue, stream, schedule or event-bus rule. The service has no worker.

## Stores

| Store | Configuration |
|---|---|
| Dashboard table | Partition key `PK`, sort key `SK`, on-demand billing, point-in-time recovery, no secondary index, no stream, no time to live. Deletion protection follows the environment. |

The records and keys of the table are in the [overview](overview.md#data-model).

## Permissions

The API function can read and write the dashboard table and put events on the shared event bus.
The seed function can read and write the table. Neither has access to any other service's
resources.

## Related

- [Overview](overview.md)
- [Events](events.md)
- [API](api.md)

---

Every section from here to the end of the page is derived from the code by
`tools/knowledge/refresh_structural_facts.py` and is not edited by hand.

## Structural facts

<!-- generated:facts:begin -->
## HTTP API (18 routes, verified from decorators)

- **GET** (8): `/dashboards`, `/dashboards/<dashboard_id>`, `/dashboards/active`, `/dashboards/platform-default`, `/dashboards/platform-default/versions`, `/dashboards/tenant-standard`, `/dashboards/tenant-standard/versions`, `/dashboards/widgets/definitions`
- **POST** (4): `/dashboards`, `/dashboards/<dashboard_id>/dismiss-update`, `/dashboards/<dashboard_id>/set-default`, `/dashboards/reset`
- **PUT** (4): `/dashboards/<dashboard_id>`, `/dashboards/platform-default`, `/dashboards/tenant-standard`, `/dashboards/widgets/definitions/<widget_type>`
- **DELETE** (2): `/dashboards/<dashboard_id>`, `/dashboards/tenant-standard`

## Events

Defined in `domain/events.py` (8): `DashboardCreated`, `DashboardDeleted`, `DashboardLayoutUpdated`, `WidgetAdded`, `WidgetRemoved`, `TenantStandardUpdated`, `TenantStandardRemoved`, `PlatformDefaultUpdated`.

Confirmed emitted via direct `publish_event(Class(...))` (8): `DashboardCreated`, `DashboardDeleted`, `DashboardLayoutUpdated`, `PlatformDefaultUpdated`, `TenantStandardRemoved`, `TenantStandardUpdated`, `WidgetAdded`, `WidgetRemoved`.

## Python domain modules (4)

`events`, `models`, `realtime`, `services`

## DynamoDB tables (declared in service stack)

`DynamoConst.DASHBOARD_TABLE`, `self._dashboard_table.table_name`

## shared_utilities imports (AST)

`(root)`, `api_helpers`, `dynamo_utils`, `event_constants`, `events`, `exceptions`, `health_route`, `models`, `pagination`, `tenant_keys`, `time_utils`
<!-- generated:facts:end -->
