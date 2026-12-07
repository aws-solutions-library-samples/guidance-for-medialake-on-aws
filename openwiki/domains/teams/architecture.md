---
type: Domain Reference
title: Teams architecture
description: The components of the Teams service, what triggers each, the stores it uses, and code-derived structural facts.
status: draft
owners:
- media-platform
resource_refs:
- domain-layer:domain-teams
sources:
- id: teams-stack
  title: infra/stacks/teams_service_stack.py
  resource: ../../../infra/stacks/teams_service_stack.py
- id: teams-construct
  title: infra/constructs/domain/teams_service.py
  resource: ../../../infra/constructs/domain/teams_service.py
- id: teams-api-handler
  title: backend/src/teams/api/handler.py
  resource: ../../../backend/src/teams/api/handler.py
- id: teams-workers
  title: backend/src/teams/workers
  resource: ../../../backend/src/teams/workers
provenance:
  extracted:
  - '17 HTTP route(s) parsed from @app.<verb>() decorators (verb+path).'
  - '8 event class(es) defined in domain/events.py; 8 class(es) confirmed emitted via a direct publish_event(Class(...)) call.'
  - 'Emission mechanisms detected: direct_publish_event_class, private_publish_helper, publish_event(variable).'
  - '1 worker directory/directories with handler.py.'
  inferred:
  - The components, triggers and stores of the Teams service.
---

# Teams architecture

## Components

```mermaid
flowchart LR
    client[API clients] --> gw[API Gateway]
    gw --> authz[Custom authorizer]
    gw --> api[Teams API function]
    api --> table[(teams table)]
    api --> usersTable[(users table, read-only)]
    api --> permTable[(permissions table, read-only)]
    api --> usersApi[Users API]
    api --> bus{{Event bus}}
    bus -- TenantDeletionRequested --> rule[EventBridge rule]
    rule --> worker[Deprovision worker]
    rule -. after retries .-> dlq[[Dead-letter queue]]
    worker --> table
    worker --> bus
```

The diagram shows the API function with its table, read-only tables and event publishing, and the
rule that delivers tenant deletion to the deprovision worker, with its dead-letter queue.

`TeamsServiceStack` owns the `teams` table and the `TeamsService` construct. The table has the
indexes `GSI1` and `GSI2`, a time-to-live attribute named `ttl`, and on-demand billing. The Teams
API (`backend/src/teams/api/`) serves every route under `/teams` through one function behind the
`/teams/{proxy+}` resource. The domain and infrastructure code load from the
`domain-teams` layer.

## Workers

| Worker | Trigger | Purpose |
|---|---|---|
| `deprovision_tenant` | EventBridge rule on source `media-lake.tenants`, detail type `TenantDeletionRequested`; two retries, then a dedicated dead-letter queue | Erase a deleted tenant's teams, members, administrator grants and projections, then publish `TenantDataErased`. |

## Stores

| Store | Use |
|---|---|
| `teams` table | Teams, members, administrator grants and the member's-teams projection. See [overview](overview.md#data-model). |

## Related

- [Overview](overview.md)
- [Events](events.md)
- [Lifecycle](lifecycle.md)
- [API](api.md)

---

Every section from here to the end of the page is derived from the code by
`tools/knowledge/refresh_structural_facts.py` and is not edited by hand.

## Structural facts

<!-- generated:facts:begin -->
## HTTP API (17 routes, verified from decorators)

- **GET** (7): `/teams`, `/teams/<team_id>`, `/teams/<team_id>/admin-check`, `/teams/<team_id>/admins`, `/teams/<team_id>/member-ids`, `/teams/<team_id>/members`, `/teams/available-users`
- **POST** (5): `/teams`, `/teams/<team_id>/admins`, `/teams/<team_id>/members`, `/teams/<team_id>/restore`, `/teams/keep-existing`
- **PATCH** (2): `/teams/<team_id>`, `/teams/<team_id>/permission-sets`
- **DELETE** (3): `/teams/<team_id>`, `/teams/<team_id>/admins/<user_id>`, `/teams/<team_id>/members/<member_id>`

## Events

Defined in `domain/events.py` (8): `TeamCreated`, `TeamUpdated`, `TeamDeleted`, `TeamRestored`, `TeamMemberAdded`, `TeamMemberRemoved`, `TeamPermissionsUpdated`, `TenantDataErased`.

Confirmed emitted via direct `publish_event(Class(...))` (8): `TeamCreated`, `TeamDeleted`, `TeamMemberAdded`, `TeamMemberRemoved`, `TeamPermissionsUpdated`, `TeamRestored`, `TeamUpdated`, `TenantDataErased`.

> Emission also uses indirection (private_publish_helper, publish_event(variable)), so the confirmed-direct list is a **lower bound**; the full emitted set was not exhaustively traced.

## Worker directories with handler.py (1)

`deprovision_tenant`

Trigger type (queue/stream/schedule/rule) is not inferred from the name; check the CDK event source.

## Python domain modules (4)

`events`, `models`, `services`, `validation`

## shared_utilities imports (AST)

`(root)`, `events`, `exceptions`, `health_route`, `membership`, `models`, `request_context`, `service_signing`, `service_urls`, `tenant_admins`
<!-- generated:facts:end -->
