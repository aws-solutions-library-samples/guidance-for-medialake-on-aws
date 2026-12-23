---
type: Domain Reference
title: Permissions architecture
description: The components of the Permissions service, what triggers each worker, the stores it uses, and code-derived
  structural facts.
status: draft
owners:
- media-platform
resource_refs:
- stack:PermissionsServiceStack
- domain-layer:domain-permissions
sources:
- id: permissions-stack
  title: infra/stacks/permissions_service_stack.py
  resource: ../../../infra/stacks/permissions_service_stack.py
- id: permissions-construct
  title: infra/constructs/domain/permissions_service.py
  resource: ../../../infra/constructs/domain/permissions_service.py
- id: permissions-constants
  title: infra/constants/_services/permissions.py
  resource: ../../../infra/constants/_services/permissions.py
- id: permissions-api-handler
  title: backend/src/permissions/api/handler.py
  resource: ../../../backend/src/permissions/api/handler.py
- id: permissions-workers
  title: backend/src/permissions/workers
  resource: ../../../backend/src/permissions/workers
- id: seed-permission-sets
  title: infra/custom_resources/seed_permission_sets/handler.py
  resource: ../../../infra/custom_resources/seed_permission_sets/handler.py
provenance:
  extracted:
  - '16 HTTP route(s) parsed from @app.<verb>() decorators (verb+path).'
  - '7 event class(es) defined in domain/events.py; 7 class(es) confirmed emitted via a direct publish_event(Class(...)) call.'
  - 'Emission mechanisms detected: direct_publish_event_class, private_publish_helper, publish_event(variable).'
  - 'DynamoDB table_name values declared in the service stack: users_table_name.'
  - '3 worker directory/directories with handler.py.'
  inferred:
  - The components, triggers and stores of the Permissions service.
---

# Permissions architecture

## Components

```mermaid
flowchart LR
    client[API clients] --> gw[API Gateway]
    gw --> api[Permissions API function]
    api --> table[(permissions table)]
    api --> bus{{Event bus}}
    api -- signed GET --> gw
    bus --> rule1[Permission events rule]
    bus --> rule2[Teams and users rule]
    bus --> rule3[TenantCreated rule]
    rule1 --> resolve[Resolve worker]
    rule2 --> resolve
    rule3 --> provision[Provision worker]
    resolve --> table
    resolve -. failed .-> dlq1[[Resolve dead-letter queue]]
    provision --> table
    provision --> users[(Users table)]
    provision --> config[(Config table)]
    provision --> cognito[Cognito]
    provision -. failed .-> dlq2[[Provision dead-letter queue]]
    seed[Seed custom resource] --> table
    seed --> bus
```

The diagram shows the API function, the two workers with the rules that trigger them and their
dead-letter queues, the stores each component writes, and the deploy-time seed. The dashed arrow
from the API function to the gateway is its signed call to the Schema service.

`PermissionsServiceStack` deploys the service. It imports the shared REST API, the authorizer and
the `domain-permissions` Lambda layer, creates the table, the functions, the rules and the seed, and
triggers an API deployment.

The Permissions API function (`backend/src/permissions/api/`) serves every route under
`/permissions`, including the health route. It has no provisioned concurrency. The `domain` and
`infra` packages come from the `domain-permissions` layer and are excluded from the function's own
code. Route modules register after the health route, `GET /permissions/registry` and
`GET /permissions/tenant-admins`, so the static paths win over `/permissions/{psId}`.

## Workers

| Worker | Trigger | Purpose |
|---|---|---|
| `resolve_team_permissions` (function `permissions-resolve-worker`) | Rule on source `media-lake.permissions` for the permission-set and assignment detail types; rules on `media-lake.teams` (`TeamMemberAdded`, `TeamMemberRemoved`, `TeamPermissionsUpdated`, `TeamDeleted`) and `media-lake.users` (`UserDeleted`) that only record a metric | Recompute the resolved permissions of every principal that a set or an assignment affects. |
| `provision_tenant` (function `permissions-provision-tenant-worker`) | Rule on source `media-lake.tenants`, detail type `TenantCreated` | Seed a new tenant's system sets, role records, default resources and first administrator. |

Each worker target retries twice and sends a failed event to its own dead-letter queue. Each queue
has two alarms: one on the age of the oldest message, and one that fires when the dead-letter
escalator records a message from the queue in the failed-message store, where an operator finds the
failed event. See [resolution](resolution.md) and
[provisioning](provisioning.md).

## Seed

A custom resource runs the function `permissions-seed` on create and update. It seeds the `default`
tenant, re-applies the system sets to other tenants when the definitions change, and publishes
`PermissionSetUpdated` for them. See [provisioning](provisioning.md#deploy-time-seed).

## Access

| Component | Table and service access |
|---|---|
| API function | Read and write on the permissions table; `PutEvents` on the event bus; `execute-api:Invoke` on the Schema `by-namespace` route; `Query` on the indexes of the Users table; `GetItem` and `Query` on the Teams table. |
| Resolve worker | Read and write on the permissions table. |
| Provision worker | Read and write on the permissions table; `GetItem`, `PutItem`, `UpdateItem`, `Query` and `ConditionCheckItem` on the Users table and its indexes; `GetItem`, `PutItem`, `UpdateItem` and `Query` on the Config table and its indexes; `AdminCreateUser` and `AdminGetUser` on the user pool. |
| Seed function | Read and write on the permissions table; `PutEvents` on the event bus. |

## Stores

The permissions table is on-demand, has point-in-time recovery and AWS-managed encryption, and
declares the time-to-live attribute `ttl`. The service writes no `ttl` value. It has the indexes
`GSI1` (the sets of a tenant) and `GSI2` (the principals of a set). The keys are in the
[overview](overview.md#data-model).

## Related

- [Overview](overview.md)
- [Events](events.md)
- [API](api.md)

---

Every section from here to the end of the page is derived from the code by
`tools/knowledge/refresh_structural_facts.py` and is not edited by hand.

## Structural facts

<!-- generated:facts:begin -->
## HTTP API (16 routes, verified from decorators)

- **GET** (8): `/permissions`, `/permissions/<ps_id>`, `/permissions/<ps_id>/effective`, `/permissions/<ps_id>/teams`, `/permissions/<ps_id>/users`, `/permissions/registry`, `/permissions/teams/<team_id>/sets`, `/permissions/tenant-admins`
- **POST** (3): `/permissions`, `/permissions/<ps_id>/teams`, `/permissions/<ps_id>/users`
- **PUT** (1): `/permissions/<ps_id>/restore`
- **PATCH** (1): `/permissions/<ps_id>`
- **DELETE** (3): `/permissions/<ps_id>`, `/permissions/<ps_id>/teams/<team_name>`, `/permissions/<ps_id>/users/<user_id>`

## Events

Defined in `domain/events.py` (7): `PermissionSetCreated`, `PermissionSetUpdated`, `PermissionSetDeleted`, `TeamPermissionSetAssigned`, `TeamPermissionSetUnassigned`, `PrincipalPermissionSetAssigned`, `PrincipalPermissionSetUnassigned`.

Confirmed emitted via direct `publish_event(Class(...))` (7): `PermissionSetCreated`, `PermissionSetDeleted`, `PermissionSetUpdated`, `PrincipalPermissionSetAssigned`, `PrincipalPermissionSetUnassigned`, `TeamPermissionSetAssigned`, `TeamPermissionSetUnassigned`.

> Emission also uses indirection (private_publish_helper, publish_event(variable)), so the confirmed-direct list is a **lower bound**; the full emitted set was not exhaustively traced.

## Consumed events (registry)

`contracts/consumers.json` registers this domain as consuming: `tenant-deletion-requested`. Corroborate with the domain CDK rule before treating as live.

## Worker directories with handler.py (3)

`provision_tenant`, `resolve_team_permissions`, `tenant_erasure`

Trigger type (queue/stream/schedule/rule) is not inferred from the name; check the CDK event source.

## Python domain modules (4)

`events`, `models`, `services`, `validation`

## DynamoDB tables (declared in service stack)

`users_table_name`

## shared_utilities imports (AST)

`(root)`, `dynamo_utils`, `events`, `exceptions`, `health_route`, `http_client`, `http_exceptions`, `membership`, `membership_projection`, `metadata_grants`, `models`, `pagination`, `permissions`, `pipeline_grants`, `service_signing`, `service_urls`, `space_manifest`, `system_config_seeds`, `system_permission_sets`, `system_seed_registry`, `tenant_admins`
<!-- generated:facts:end -->
