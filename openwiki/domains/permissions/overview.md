---
type: Domain Overview
id: domain-permissions
title: Permissions
description: The Permissions service stores each tenant's permission sets, assigns them to users, teams and roles, and
  resolves the permissions each principal holds.
status: draft
owners:
- media-platform
resource_refs:
- stack:PermissionsServiceStack
- domain-layer:domain-permissions
sources:
- id: backend-src-permissions
  title: backend/src/permissions
  resource: ../../../backend/src/permissions
- id: permissions-stack
  title: infra/stacks/permissions_service_stack.py
  resource: ../../../infra/stacks/permissions_service_stack.py
- id: permissions-construct
  title: infra/constructs/domain/permissions_service.py
  resource: ../../../infra/constructs/domain/permissions_service.py
- id: permissions-constants
  title: infra/constants/_services/permissions.py
  resource: ../../../infra/constants/_services/permissions.py
- id: route-permissions
  title: backend/src/auth/custom_authorizer/route_permissions.py
  resource: ../../../backend/src/auth/custom_authorizer/route_permissions.py
- id: shared-permissions
  title: layers/shared-utilities/python/shared_utilities/permissions.py
  resource: ../../../layers/shared-utilities/python/shared_utilities/permissions.py
- id: deploy-config-models
  title: infra/config/models/yaml_models.py
  resource: ../../../infra/config/models/yaml_models.py
---

# Permissions

## Purpose

The Permissions service decides what each member of a tenant may do. A tenant administrator
authors permission sets, which are named collections of permission strings together with
pipeline grants and metadata grants. The administrator assigns each set to users, teams or
roles. The service then computes, for every principal, the union of the permissions that its
sets grant and stores the result where the token-minting path reads it.

## Responsibilities

The service owns:

- permission-set records and their lifecycle: create, read, update, archive and restore;
- the validation of permission strings against the shared permission registry;
- pipeline grants and metadata grants carried by a permission set;
- assignment of permission sets to users and teams, and the assignment records of roles;
- the resolved permissions of every principal, recomputed whenever a set or an assignment changes;
- the system permission sets (Viewer, Editor, Tenant administrators and, in the `default` tenant,
  Platform operators) and the seeding of them for every tenant;
- the first administrator of a new tenant;
- the guards that prevent privilege escalation: the platform-authority guard, the metadata-grants
  guard and the last-administrator rule.

It does not own:

| Concern | Owner |
|---|---|
| The registry of permission strings and the matching rules | `layers/shared-utilities/python/shared_utilities/permissions.py` |
| Enforcing a permission on a request | [Auth](../auth/overview.md), through the custom authorizer |
| Putting the resolved permissions into a token | [Auth](../auth/overview.md), through the pre-token Lambda |
| Tenant records and memberships | [Tenants](../tenants/overview.md) and [Users](../users/overview.md) |
| Team records and team members | [Teams](../teams/overview.md) |
| Whether a metadata namespace exists | [Schema](../schema/overview.md) |

## Key concepts

| Term | Meaning |
|---|---|
| Permission string | A capability in the form `resource:action`, for example `assets:read`. Either part may be a wildcard. A resource may be a hierarchy pattern such as `platform.*`. |
| Permission set | A named record in one tenant that maps permission strings to `true`, and carries pipeline grants and metadata grants. |
| System set | A permission set whose identifier is fixed: `system-viewer`, `system-editor`, `tenant-administrators` and `platform-operators`. |
| Principal | The subject of an assignment: a `USER`, a `TEAM` or a `ROLE`. |
| Assignment | A record that gives one principal one permission set. |
| Resolved permissions | The normalized union of the permissions of every active set assigned to a principal, stored as one record per principal. |
| Pipeline grant | A per-action right over pipelines, selected by identifier or tag. |
| Metadata grant | A per-action right to write, promote or roll back metadata in named namespaces. |
| Platform authority | The right to act on the `platform` namespace of permissions. A tenant wildcard never grants it. |
| Last-administrator rule | The rule that a tenant keeps at least one active member who holds `*:*`. |

The permission model and tenant scoping are described in
[Authentication and authorization](../../concepts/authentication-authorization.md) and
[Tenant scoping](../../concepts/tenancy.md).

## Architecture

```mermaid
flowchart LR
    admin[Tenant administrators] --> api[Permissions API]
    api --> table[(permissions table)]
    api --> bus{{Event bus}}
    api -- signed GET --> schema[Schema API]
    api -- read only --> members[(users and teams tables)]
    bus -- permission events --> resolve[Resolve worker]
    resolve --> table
    tenants[Tenants] -- TenantCreated --> bus
    bus -- TenantCreated --> provision[Provision worker]
    provision --> table
    provision --> cognito[Cognito]
    seed[Deploy-time seed] --> table
    table -- resolved permissions --> pretoken[Pre-token Lambda]
```

The diagram shows the API that authors sets and assignments, the two workers that react to events,
the deploy-time seed, and the pre-token Lambda that reads the resolved permissions from the table.

One Lambda function serves the HTTP API. Two workers react to events: the resolve worker
recomputes resolved permissions, and the provision worker seeds a new tenant. A custom resource
seeds the `default` tenant at deploy time. See [architecture](architecture.md), [resolution](resolution.md)
and [provisioning](provisioning.md).

## Data model

All records live in one DynamoDB table, `permissions`, with two global secondary indexes. Every
partition key starts with the tenant.

```mermaid
erDiagram
    PERMISSION_SET ||--o{ ASSIGNMENT : "is given by"
    PRINCIPAL ||--o{ ASSIGNMENT : holds
    PRINCIPAL ||--o| RESOLVED_PERMISSIONS : "is resolved to"
    PERMISSION_SET {
        string partition_key PK "TENANT#id#PS#psId"
        string sort_key "METADATA"
        string status "active or archived"
        int version
    }
    ASSIGNMENT {
        string partition_key PK "TENANT#id#TYPE#principalId"
        string sort_key "PS_ASSIGNMENT#psId"
        string reverse_key "TYPE#principalId"
    }
    RESOLVED_PERMISSIONS {
        string partition_key PK "TENANT#id#TYPE#principalId"
        string sort_key "RESOLVED_PERMISSIONS"
        list permissions
        list source_permission_sets
    }
```

The diagram shows that a permission set is linked to principals through assignment records, and
that each principal has at most one resolved-permissions record.

| Record | Partition key | Sort key | Index keys |
|---|---|---|---|
| Permission set | `TENANT#{tenantId}#PS#{permissionSetId}` | `METADATA` | `GSI1PK` `TENANT#{tenantId}#PERMISSION_SETS`, `GSI1SK` `PS#{permissionSetId}` |
| Assignment | `TENANT#{tenantId}#{TYPE}#{principalId}` | `PS_ASSIGNMENT#{permissionSetId}` | `GSI2PK` `TENANT#{tenantId}#PS#{permissionSetId}`, `GSI2SK` `{TYPE}#{principalId}` |
| Resolved permissions | `TENANT#{tenantId}#{TYPE}#{principalId}` | `RESOLVED_PERMISSIONS` | none |
| System seed marker | `TENANT#{tenantId}#SYSTEM_SEED` | `MARKER` | none |

`{TYPE}` is `USER`, `TEAM` or `ROLE`. The first index lists the sets of a tenant. The second index
lists the principals that hold a set. A permission-set record stores `name`, `description`,
`permissions`, `pipeline_grants`, `metadata_grants`, `status`, `version`, `created_by`,
`updated_by`, `created_at`, `updated_at`, and for an archived set `archived_at` and
`scheduled_purge_at`. Business attributes are snake_case; structural keys are upper case.

A set is archived rather than deleted. The service records `scheduled_purge_at` 90 days after the
archive time. No worker in this service deletes an archived set or its assignments.

The table is read by the pre-token Lambda and by the gateway-client strategy of the custom authorizer
(resolved permissions of roles, users and teams), and by the tenant-admin directory that
[Tenants](../tenants/overview.md) and [Teams](../teams/overview.md) use for the last-administrator
rule. The assignment and resolved
records are described in [resolution](resolution.md).

## Interfaces

| Interface | Reference |
|---|---|
| HTTP API, `/permissions` | [API](api.md) |
| Events | [Events](events.md) |
| Error codes | The error tables in each topic page, and the shared catalog in `layers/shared-utilities/python/shared_utilities/exceptions.py` |
| Permissions | `backend/src/auth/custom_authorizer/route_permissions.py` |

Each route requires one permission at the API edge:

| Routes | Permission |
|---|---|
| List sets | `permissions:list` |
| Create a set | `permissions:create` |
| Get a set, get its effective permissions, list its users, list its teams, list the sets of a team | `permissions:read` |
| Update a set | `permissions:update` |
| Archive a set | `permissions:delete` |
| Restore a set | `permissions:restore` |
| Assign a user or a team | `permissions.assignments:add` |
| Unassign a user or a team | `permissions.assignments:remove` |

The registry route, `GET /permissions/registry`, has no entry of its own in `route_permissions.py`
and resolves through the `permissions/*` pattern to `permissions:read`. The health route `GET`
`/permissions/health` requires `platform.observability:read`.

`GET /permissions/tenant-admins` returns the user ids of the tenant's active administrators: the
active members who hold `*:*` by role, team or direct grant, as the last-admin rule counts them.
It has its own entry and requires `permissions:list`. A service that must tell the administrators
something reads it instead of the Users, Permissions and Teams tables; the notifications
integration-authorization bridge does, as `NotificationsService`, whose ceiling holds
`permissions:list` and `teams.members:list`. A directory that is not configured answers 503, so a
caller retries and never reads a failure as "no administrators".

Beyond the edge permission, the service checks further capabilities of the caller:

- `permissions:manage_metadata_grants` to write `metadataGrants`;
- `platform.permissions:manage` to update, archive or restore a system set;
- every `platform` permission that a set grants, to assign that set.

See [permission sets](permission-sets.md) and [grants](grants.md).

## Configuration

The service has no block in the deployment configuration. Its settings are constants in code or are set as
environment variables of the functions.

| Setting | Value | Used by |
|---|---|---|
| `PERMISSIONS_TABLE_NAME` | The `permissions` table | API, resolve worker, provision worker |
| `USERS_TABLE_NAME` | The Users table | API (read only), provision worker |
| `TEAMS_TABLE_NAME` | The Teams table | API (read only) |
| `CONFIG_TABLE_NAME` | The Config table | Provision worker |
| `COGNITO_USER_POOL_ID` | The user pool | Provision worker |
| `PLATFORM_API_BASE_URL` | The shared REST API base URL, ending in `/v1` | API, for the namespace check |
| `EVENT_BUS_NAME` | The platform event bus, injected into the API function | API, to publish permission-set and assignment events |
| `DefaultTenantId` | `default` | Seed custom resource |
| `RESOLVE_WORKER_RETRY_ATTEMPTS` | 2 | Retries of the resolve worker target before its dead-letter queue |
| `PROVISION_WORKER_RETRY_ATTEMPTS` | 2 | Retries of the provision worker target before its dead-letter queue |

The retry settings are constants in `infra/constants/_services/permissions.py`, not deployment
configuration keys. The API function runs with no provisioned concurrency.

## Dependencies

| Calls | For |
|---|---|
| DynamoDB `permissions` table | Every record of the service. |
| DynamoDB Users and Teams tables (read only) | The last-administrator rule. |
| DynamoDB Users and Config tables, Cognito | Provisioning a new tenant and its first administrator. |
| Schema API, `GET` `/schemas/blocks/by-namespace/{namespace}` | Checking that a metadata-grant namespace exists. |
| EventBridge | Publishing and receiving events. |

| Called by | For |
|---|---|
| The web application and API clients | Every route. |
| The pre-token Lambda | Reading resolved permissions to build the access token. |
| The custom authorizer | The route-to-permission table and the permission registry. |
| Tenants | `TenantCreated`, which starts provisioning. |
| Tenants and Teams | The shared tenant-admin directory, which reads this table. |

## Security and tenancy

- Every partition key starts with `TENANT#{tenantId}`. The tenant comes from the request context
  and never from the request body, so a caller cannot read or change another tenant's sets.
- Permission sets are permit-only. A permission string maps to `true`; a value of `false` is
  rejected on create and update.
- A tenant wildcard `*:*` never grants a permission in the `platform` namespace. The service uses
  the shared `permission_granted` matcher for every check and adds no shortcut for `*:*`.
- A system set can be changed only by a caller who holds `platform.permissions:manage`.
- A set that grants a `platform` permission can be assigned only by a caller who holds that
  permission, so an assignment cannot raise the assigner's own authority.
- Changing `metadataGrants` needs `permissions:manage_metadata_grants`; `permissions:update` is
  not enough.
- The last-administrator rule blocks any change that would leave a tenant without an active holder
  of `*:*`.
- The API function can read the Users and Teams tables only through the index and item reads that
  the rule needs, and it can call only the Schema `by-namespace` route of the shared REST API.
- The permissions table uses on-demand billing, point-in-time recovery and AWS-managed encryption.
- The resolve worker and the provision worker run with the table's read and write grants only; the
  provision worker also has scoped grants on the Users table, the Config table and two Cognito
  actions.

## Limits

| Limit | Value | Reference |
|---|---|---|
| Permission-set name | 1 to 255 characters | [Permission sets](permission-sets.md) |
| Permission-set description | 2,000 characters | [Permission sets](permission-sets.md) |
| Page size of the list route | 20 by default, 100 at most | [Permission sets](permission-sets.md) |
| Metadata grants per set | 500 | [Grants](grants.md) |
| Namespaces per metadata grant | 1,000 | [Grants](grants.md) |
| Distinct namespaces per set | 10,000 | [Grants](grants.md) |
| Timeout of one namespace lookup | 8 seconds | [Grants](grants.md) |
| Retention of an archived set before its recorded purge time | 90 days | [Permission sets](permission-sets.md) |

## Operations

- Each worker target retries twice and then sends the event to a dedicated dead-letter queue,
  `permissions-resolve-worker-dlq` for the resolve worker and
  `permissions-provision-tenant-worker-dlq` for the provision worker. Each queue has two alarms that publish to the platform alarm topic: one on the age of the oldest message, and one that fires when the dead-letter escalator records a message from the queue in the failed-message store. The escalator moves a failed event into that store within seconds, so an operator finds the failed event there.
- The resolve worker emits the metric `UnhandledRoutedEvent` when a routed event carries neither a
  principal nor a permission set.
- The provision worker emits `TenantProvisioned`, `TenantProvisionedWithoutAdmin`,
  `TenantProvisioningSkipped` and `TenantProvisioningFailed`.
- The health route runs a `describe_table` probe of the permissions table.
- A failed publish does not fail the request. The service logs a warning, and the resolved
  permissions of the affected principals stay as they were until the next event for the same set or
  principal.

## Related

- [Permission sets](permission-sets.md)
- [Grants](grants.md)
- [Resolution](resolution.md)
- [Provisioning](provisioning.md)
- [Events](events.md)
- [Architecture](architecture.md)
- [API](api.md)
- [Authentication and authorization](../../concepts/authentication-authorization.md)
- [Tenant scoping](../../concepts/tenancy.md)
- [Domain layering](../../concepts/domain-layering.md)
- [API runtime](../../concepts/api-runtime.md)
- [Auth](../auth/overview.md)
- [Tenants](../tenants/overview.md)
- [Teams](../teams/overview.md)
