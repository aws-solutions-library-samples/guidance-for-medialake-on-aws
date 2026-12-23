---
type: Domain Reference
title: Tenants architecture
description: The components of the Tenants service, the stores and permissions it uses, and code-derived structural facts.
status: draft
owners:
- media-platform
resource_refs:
- domain-layer:domain-tenants
sources:
- id: tenants-stack
  title: infra/stacks/tenants_service_stack.py
  resource: ../../../infra/stacks/tenants_service_stack.py
- id: tenants-api-handler
  title: backend/src/tenants/api/handler.py
  resource: ../../../backend/src/tenants/api/handler.py
- id: tenants-repository
  title: backend/src/tenants/infra/repository.py
  resource: ../../../backend/src/tenants/infra/repository.py
- id: tenants-domain-layer
  title: layers/domain-tenants/pyproject.toml
  resource: ../../../layers/domain-tenants/pyproject.toml
provenance:
  extracted:
  - '30 HTTP route(s) parsed from @app.<verb>() decorators (verb+path).'
  - '14 event class(es) defined in domain/events.py; 14 class(es) confirmed emitted via a direct publish_event(Class(...)) call.'
  - 'Emission mechanisms detected: direct_publish_event_class.'
  - 'CDK detail_type patterns in the service stack: ContentIndexReconciled.'
  - '1 worker directory/directories with handler.py.'
  inferred:
  - The components, triggers and stores of the Tenants service.
---

# Tenants architecture

## Components

```mermaid
flowchart LR
    client[API clients] --> gw[API Gateway]
    gw -- authorizer --> auth[Custom authorizer]
    gw --> fn[Tenants API function]
    fn --> config[(Config table)]
    fn --> users[(Users table)]
    fn -. read .-> teams[(Teams table)]
    fn -. read .-> perms[(Permissions table)]
    fn -. read .-> cognito[Cognito user pool]
    fn --> bus{{Event bus}}
    bus --> rules[Rules of other domains]
```

The diagram shows the single function behind the `/tenants` resource, the stores it writes, the
stores it only reads, and the event bus that carries its events to other domains.

`TenantsServiceStack` deploys one function, `TenantsApi`, from `backend/src/tenants/api`. The
function serves every route under `/tenants` through the shared REST API and the shared
authorizer. The stack also adds a top-level `invitations` resource that accepts `POST` only,
because `POST /invitations/accept` is called by a person who is not yet a member of any tenant
and lives outside the `/tenants` path. The handler registers the health route first, then the
route modules for display, summary, delegation, invitations, members and tenants. The display
module registers `GET /tenants/displays` before the dynamic `GET /tenants/{tenantId}` route, so
the order matters. The function
reads the domain code from the `domain-tenants` layer, which packages `backend/src/tenants/domain`
and `backend/src/tenants/infra`.

## Triggers

The API function reacts to no event. One worker, `ActivateTenantFn`, reads `ContentIndexReconciled` (source `media-lake.indexes`) through a queue with a dead-letter queue, with a maximum concurrency of 5. The worker has `dynamodb:UpdateItem` on the Config table only. The service has no schedules or stream mappings.

## Stores

| Store | Access | Records |
|---|---|---|
| Config table | Read, write, delete, scan | Tenant records, delegation postures and invitations. The function can also query the table's indexes. |
| Users table | Read, write, delete, condition check | Memberships and active-tenant pointers, through the shared membership store. |
| Teams table | Read | Active team count for the summary, team status and members for the last-administrator rule. |
| Permissions table | Read through its indexes | Permission sets and assignments for the last-administrator rule. |
| Cognito user pool | `AdminGetUser`, `ListUsers` | A new member's identity. |

Key shapes:

| Record | Key |
|---|---|
| Tenant | `PK` `TENANT#{tenantId}`, `SK` `CONFIG` |
| Delegation posture | `PK` `TENANT#{tenantId}`, `SK` `DELEGATION#{capability}` |
| Invitation | `PK` `TENANT#{tenantId}`, `SK` `INVITE#{email}` |
| Invitation token pointer | `PK` `INVITE_TOKEN#{token}`, `SK` `INVITE` |
| Membership | `PK` `USER#{userId}`, `SK` `MEMBERSHIP#TENANT#{tenantId}`; `GSI1PK` `TENANT#{tenantId}`, `GSI1SK` `MEMBER#{userId}` |
| Active-tenant pointer | `PK` `USER#{userId}`, `SK` `ACTIVE_TENANT` |
| Team (counted) | `GSI1PK` `TENANT#{tenantId}#TEAMS`, `GSI1SK` `TEAM#{teamId}` |

Business attributes are stored in snake_case; the structural keys are upper case. The tenant list
is a scan of the Config table filtered on the entity type `TENANT`.

## Permissions of the function role

The role holds `GetItem`, `PutItem`, `UpdateItem`, `DeleteItem`, `Query`, `Scan` and
`DescribeTable` on the Config table and its indexes. It holds `GetItem`, `PutItem`, `UpdateItem`,
`DeleteItem`, `Query` and `ConditionCheckItem` on the Users table and its indexes, `Query` on the
Permissions table's indexes, and `Query` and `GetItem` on the Teams table and its indexes. It
holds `cognito-idp:AdminGetUser` and `cognito-idp:ListUsers` on the one user pool, and permission
to put events on the application event bus. `ConditionCheckItem` is needed because setting the
active-tenant pointer is a transaction that first checks the membership is active.

## Related

- [Overview](overview.md)
- [Events](events.md)
- [API](api.md)

---

Every section from here to the end of the page is derived from the code by
`tools/knowledge/refresh_structural_facts.py` and is not edited by hand.

## Structural facts

<!-- generated:facts:begin -->
## HTTP API (30 routes, verified from decorators)

- **GET** (10): `/tenants`, `/tenants/<tenant_id>`, `/tenants/<tenant_id>/delegation`, `/tenants/<tenant_id>/display`, `/tenants/<tenant_id>/invitations`, `/tenants/<tenant_id>/members`, `/tenants/<tenant_id>/settings`, `/tenants/<tenant_id>/summary`, `/tenants/displays`, `/tenants/member-settings`
- **POST** (11): `/invitations/accept`, `/tenants`, `/tenants/<tenant_id>/deactivate`, `/tenants/<tenant_id>/erasure/redrive`, `/tenants/<tenant_id>/invitations`, `/tenants/<tenant_id>/invitations/<email>/resend`, `/tenants/<tenant_id>/members`, `/tenants/<tenant_id>/members/<user_id>/reactivate`, `/tenants/<tenant_id>/members/<user_id>/suspend`, `/tenants/<tenant_id>/reactivate`, `/tenants/<tenant_id>/suspend`
- **PUT** (1): `/tenants/<tenant_id>/delegation/<capability>`
- **PATCH** (5): `/tenants/<tenant_id>`, `/tenants/<tenant_id>/branding`, `/tenants/<tenant_id>/limits`, `/tenants/<tenant_id>/members/<user_id>/role`, `/tenants/<tenant_id>/settings`
- **DELETE** (3): `/tenants/<tenant_id>`, `/tenants/<tenant_id>/invitations/<email>`, `/tenants/<tenant_id>/members/<user_id>`

## Events

Defined in `domain/events.py` (14): `TenantCreated`, `TenantUpdated`, `TenantDeleted`, `TenantDeletionRequested`, `TenantDataErased`, `TenantDeactivated`, `TenantReactivated`, `TenantSuspended`, `MemberAdded`, `MemberSuspended`, `MemberReactivated`, `MemberRemoved`, `MemberRoleUpdated`, `TenantActivated`.

Confirmed emitted via direct `publish_event(Class(...))` (14): `MemberAdded`, `MemberReactivated`, `MemberRemoved`, `MemberRoleUpdated`, `MemberSuspended`, `TenantActivated`, `TenantCreated`, `TenantDataErased`, `TenantDeactivated`, `TenantDeleted`, `TenantDeletionRequested`, `TenantReactivated`, `TenantSuspended`, `TenantUpdated`.

## Consumed events (registry)

`contracts/consumers.json` registers this domain as consuming: `content-index-reconciled`. Corroborate with the domain CDK rule before treating as live.

## CDK EventBridge detail-type patterns

`ContentIndexReconciled`

Literal/symbolic patterns from the service stack; symbolic constants are not rewritten as guessed wire values.

## Worker directories with handler.py (1)

`activate_tenant`

Trigger type (queue/stream/schedule/rule) is not inferred from the name; check the CDK event source.

## Python domain modules (5)

`delegation`, `events`, `models`, `services`, `validation`

## shared_utilities imports (AST)

`(root)`, `auth_utils`, `dynamo_utils`, `events`, `exceptions`, `health_route`, `id_utils`, `membership`, `membership_projection`, `membership_types`, `models`, `tenant_admins`
<!-- generated:facts:end -->
