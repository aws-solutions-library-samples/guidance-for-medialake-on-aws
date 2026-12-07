---
type: Domain Reference
title: Users architecture
description: The components of the Users service, what triggers each of them, the stores it uses,
  and code-derived structural facts.
status: draft
owners:
- media-platform
resource_refs:
- stack:UsersServiceStack
- domain-layer:domain-users
sources:
- id: users-stack
  title: infra/stacks/users_service_stack.py
  resource: ../../../infra/stacks/users_service_stack.py
- id: users-api-handler
  title: backend/src/users/api/handler.py
  resource: ../../../backend/src/users/api/handler.py
- id: users-deprovision-worker
  title: backend/src/users/workers/deprovision_tenant
  resource: ../../../backend/src/users/workers/deprovision_tenant
- id: users-seed
  title: infra/custom_resources/seed_initial_user_tenant/handler.py
  resource: ../../../infra/custom_resources/seed_initial_user_tenant/handler.py
- id: users-infra
  title: backend/src/users/infra
  resource: ../../../backend/src/users/infra
provenance:
  extracted:
  - '21 HTTP route(s) parsed from @app.<verb>() decorators (verb+path).'
  - '10 event class(es) defined in domain/events.py; 10 class(es) confirmed emitted via a direct publish_event(Class(...)) call.'
  - 'Emission mechanisms detected: direct_publish_event_class, private_publish_helper, publish_event(variable).'
  - 'CDK detail_type patterns in the service stack: MemberRemoved, TenantDeletionRequested, UserDeleted.'
  - 'DynamoDB table_name values declared in the service stack: "me", "users".'
  - '1 worker directory/directories with handler.py.'
  inferred:
  - The components, triggers and stores of the Users service.
---

# Users architecture

## Components

```mermaid
flowchart LR
    client[API clients] --> gw[API Gateway]
    gw --> api[Users API function]
    api --> table[(users table)]
    api --> cognito[Cognito user pool]
    api --> cfg[(tenant config table)]
    api --> sapi[Shared API: Tenants display, Teams]
    api --> bus{{Event bus}}
    bus -- TenantDeletionRequested --> rule[Event rule]
    rule --> dep[Deprovision worker]
    rule -. failed delivery .-> dlq[[Dead-letter queue]]
    dep --> table
    dep --> cognito
    dep --> bus
    dep -. function error .-> dlq
    cr[Seed custom resource] --> table
    cr --> cognito
```

The diagram shows the API function with the stores and services it calls, the rule that delivers a
tenant deletion to the worker with its dead-letter queue, and the custom resource that seeds the
initial administrator.

`UsersServiceStack` deploys the service. It also deploys the Me service's table, API function and
erasure worker, which [Me](../me/overview.md) describes.

The Users API function (`backend/src/users/api/`) serves `/users` and, through explicit resources
mounted under `/me`, the identity routes listed in `UsersServiceStack.IDENTITY_ROUTES_ON_ME`. A
resource that is more specific than the Me function's `/me/{proxy+}` wins, so only those paths
change hands. The function runs with 512 MB and a 35-second timeout. The handler code is
layered as `api`, `domain` and `infra`, with the `domain` and `infra` modules shipped in the
`domain-users` layer; see [domain layering](../../concepts/domain-layering.md).

Every request passes a middleware that, for paths under `/me`, requires a signed-in person. The
handler is wrapped by the shared API middleware with event logging off, so request bodies and
tokens never reach the logs.

## Functions and workers

| Component | Trigger | Purpose |
|---|---|---|
| Users API function | API Gateway | Serves `/users`, the identity routes under `/me` and `GET` `/users/health`. |
| `deprovision_tenant` | EventBridge rule on `media-lake.tenants` / `TenantDeletionRequested` | Erase the users data of a deleted tenant. See [tenant deprovisioning](deprovisioning.md). |
| Seed custom resource | CloudFormation create and update | Create the initial administrator's membership and active-tenant pointer, and grant the platform operator permission set. |

### Seed custom resource

A dedicated Lambda function reads the initial user's email from the platform's parameter store and
resolves the Cognito `sub` by attribute name, never by position. It writes the membership with
role `admin` in the `default` tenant, with the complete list row, and the active-tenant pointer,
through the shared membership store. The writes are conditional, so a repeat run leaves existing
rows as they are. It also grants the initial user the `platform-operators` permission set directly
in the Permissions table. When the user does not exist in Cognito, the run skips the seed without
failing the deployment. An update that changes the `DefaultTenantId` fails, because the seeded rows
are never rewritten. A delete keeps the seeded rows.

## Stores

| Store | Used for |
|---|---|
| `users` table | Memberships, the active-tenant pointer and profile rows; see [data model](overview.md#data-model). The `GSI1` index lists a tenant's members. |
| Cognito user pool | The identities. |
| Tenant config table | Tenant status and the list of active tenants. Read only. |

## Related

- [Overview](overview.md)
- [Events](events.md)
- [API](api.md)

---

Every section from here to the end of the page is derived from the code by
`tools/knowledge/refresh_structural_facts.py` and is not edited by hand.

## Structural facts

<!-- generated:facts:begin -->
## HTTP API (21 routes, verified from decorators)

- **GET** (9): `/me`, `/me/account`, `/me/active-tenant`, `/me/assistant-context`, `/me/tenants`, `/users`, `/users/<user_id>`, `/users/available-tenants`, `/users/global`
- **POST** (8): `/me/account/change-password`, `/users`, `/users/<user_id>/disable`, `/users/<user_id>/enable`, `/users/<user_id>/reset-password`, `/users/batch/delete`, `/users/batch/disable`, `/users/batch/enable`
- **PUT** (1): `/me/active-tenant`
- **PATCH** (2): `/me`, `/users/<user_id>`
- **DELETE** (1): `/users/<user_id>`

## Events

Defined in `domain/events.py` (10): `UserCreated`, `UserUpdated`, `UserDeleted`, `UserEnabled`, `UserDisabled`, `UserPasswordReset`, `TenantDataErased`, `ProfileUpdated`, `PasswordChanged`, `ActiveTenantChanged`.

Confirmed emitted via direct `publish_event(Class(...))` (10): `ActiveTenantChanged`, `PasswordChanged`, `ProfileUpdated`, `TenantDataErased`, `UserCreated`, `UserDeleted`, `UserDisabled`, `UserEnabled`, `UserPasswordReset`, `UserUpdated`.

> Emission also uses indirection (private_publish_helper, publish_event(variable)), so the confirmed-direct list is a **lower bound**; the full emitted set was not exhaustively traced.

## CDK EventBridge detail-type patterns

`MemberRemoved`, `TenantDeletionRequested`, `UserDeleted`

Literal/symbolic patterns from the service stack; symbolic constants are not rewritten as guessed wire values.

## Worker directories with handler.py (1)

`deprovision_tenant`

Trigger type (queue/stream/schedule/rule) is not inferred from the name; check the CDK event source.

## Python domain modules (2)

`events`, `services`

## DynamoDB tables (declared in service stack)

`"me"`, `"users"`

## shared_utilities imports (AST)

`(root)`, `dynamo_utils`, `events`, `exceptions`, `health_route`, `membership`, `membership_projection`, `membership_types`, `models`, `pagination`, `request_context`, `service_signing`, `tenant_keys`
<!-- generated:facts:end -->
