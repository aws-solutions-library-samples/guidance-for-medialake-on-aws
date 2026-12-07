---
type: Domain Topic
title: Assignment and resolution
description: How permission sets are assigned to principals, how the resolve worker computes each principal's permissions,
  and how the token path reads the result.
status: draft
owners:
- media-platform
sources:
- id: resolve-worker
  title: backend/src/permissions/workers/resolve_team_permissions/handler.py
  resource: ../../../backend/src/permissions/workers/resolve_team_permissions/handler.py
- id: permissions-repositories
  title: backend/src/permissions/infra/repositories.py
  resource: ../../../backend/src/permissions/infra/repositories.py
- id: permissions-services
  title: backend/src/permissions/domain/services.py
  resource: ../../../backend/src/permissions/domain/services.py
- id: permissions-events
  title: backend/src/permissions/domain/events.py
  resource: ../../../backend/src/permissions/domain/events.py
- id: permissions-construct
  title: infra/constructs/domain/permissions_service.py
  resource: ../../../infra/constructs/domain/permissions_service.py
- id: permissions-constants
  title: infra/constants/_services/permissions.py
  resource: ../../../infra/constants/_services/permissions.py
- id: shared-permissions
  title: layers/shared-utilities/python/shared_utilities/permissions.py
  resource: ../../../layers/shared-utilities/python/shared_utilities/permissions.py
- id: pre-token-gen
  title: backend/src/auth/pre_token_gen/handler.py
  resource: ../../../backend/src/auth/pre_token_gen/handler.py
---

# Assignment and resolution

## Overview

A permission set takes effect when it is assigned to a principal and when the principal's resolved
permissions are recomputed. Assignment is synchronous: the API writes a record. Resolution is
asynchronous: the API publishes an event, and the resolve worker rebuilds the affected principals'
resolved-permissions records. The token-minting path reads those records, so a principal sees a
change in the access token it receives after the worker has run.

## Rules and behaviour

### Principals and records

A principal is a `USER` (the Cognito subject), a `TEAM` (the team name) or a `ROLE` (`viewer`,
`editor` or `admin`). The API assigns users and teams. Seeding assigns roles. One code path serves
all three types.

An assignment record holds `tenant_id`, `principal_type`, `principal_id`, `permission_set_id`,
`assigned_by` and `assigned_at`, and its `type` is `{TYPE}_PS_ASSIGNMENT`. A team assignment also
carries `team_name`. The partition key is the principal's, so one query lists a principal's sets;
the second index lists the principals of a set. Keys are in the [overview](overview.md#data-model).

A resolved-permissions record sits in the principal's partition under the sort key
`RESOLVED_PERMISSIONS`. It holds `permissions` (a list of permission strings),
`source_permission_sets` (the identifiers of the sets loaded for the principal, archived sets included, although an archived set contributes no permissions), `resolved_at` and, for a team,
`team_name`. The record has no expiry. It is a durable projection that the worker recomputes on
every change, because the token path has no fallback that recomputes it.

### Triggers

One EventBridge rule routes events with source `media-lake.permissions` to the resolve worker. The
target retries twice and then sends the event to the dead-letter queue
`permissions-resolve-worker-dlq`.

| Detail type | Worker action |
|---|---|
| `PermissionSetCreated`, `PermissionSetUpdated`, `PermissionSetDeleted` | Recompute every principal of the set. |
| `TeamPermissionSetAssigned`, `TeamPermissionSetUnassigned` | Recompute every principal of the set. |
| `PrincipalPermissionSetAssigned`, `PrincipalPermissionSetUnassigned` | Recompute the one principal named in the event. |

An assignment of a team publishes both a principal event and a team event, so the team is
recomputed from the first and every principal of the set from the second. An assignment of a user
publishes the principal event only.

Two further rules send events from other services to the same worker:
`TeamMemberAdded`, `TeamMemberRemoved`, `TeamPermissionsUpdated` and `TeamDeleted` from
`media-lake.teams`, and `UserDeleted` from `media-lake.users`. Their payloads carry `team_id` or
`user_id` and not the `permission_set_id` or the `principal_type` and `principal_id` that the worker
reads, so the worker takes no action on them. It increments the metric
`UnhandledRoutedEvent` and logs a warning. Team membership reaches a token through the pre-token
Lambda's own read of the member's teams.

### The worker

For an event without `tenant_id` the worker logs a warning and returns. For an event with a
principal type and identifier it resolves that principal. Otherwise it reads `permission_set_id`
and resolves each principal of the set: the teams, the users and the roles listed by the second
index. An event with neither is counted as `UnhandledRoutedEvent`.

To resolve one principal, the worker:

1. lists the identifiers of the sets assigned to the principal;
2. when there are none, writes an empty resolved-permissions record and stops;
3. loads the sets in batches of 100 keys, retrying unprocessed keys;
4. skips every archived set;
5. takes the union of the permission strings that map to `true`, and subtracts any that map to
   `false`;
6. collapses the result with `normalize_scopes`, which drops every scope that another scope in the
   list already grants and keeps `platform` scopes distinct from `*:*`; and
7. writes the record with the identifiers of the loaded sets as `source_permission_sets`.

The computation is a pure function of the loaded sets, so repeating it gives the same record. A set
that was archived contributes nothing, and a restored set contributes again once its
`PermissionSetUpdated` event is processed.

The worker's Lambda is named `permissions-resolve-worker`, and its code path is
`resolve_team_permissions`, although it serves every principal type.

### Delivery

The API writes a record first and publishes afterwards. A publish that fails is logged as a warning
and does not fail the request, so the affected principals keep their earlier resolved permissions
until a later event for the same set or principal. Delivery to the worker is at least once: the
target retries and then uses the dead-letter queue. Resolution is not transactional with the write
that caused it.

```mermaid
sequenceDiagram
    participant A as Administrator
    participant P as Permissions API
    participant T as permissions table
    participant B as Event bus
    participant W as Resolve worker
    participant K as Pre-token Lambda
    A->>P: PATCH a permission set
    P->>T: conditional update
    P->>B: PermissionSetUpdated
    B->>W: event
    W->>T: list principals of the set
    W->>T: write RESOLVED_PERMISSIONS for each principal
    K->>T: read resolved permissions at sign-in
    K-->>A: access token with custom:permissions
```

The diagram shows an update to a set, the event that follows it, the worker that rewrites each
principal's record, and the pre-token Lambda that reads the records when it mints a token.

### Token path

At sign-in and at each token refresh, the pre-token Lambda reads the resolved-permissions records
of the member's role, of the member as a user, and of each of the member's teams in the active
tenant. It takes the union, normalizes it once, and writes it to the access token as
`custom:permissions`. It withholds the permissions of a suspended tenant. A change in a set
therefore appears in tokens issued after the worker has written the records, and a token already
issued keeps its earlier claim until it is refreshed. See [Auth](../auth/overview.md).

### Seeded records

The seed writes the resolved-permissions record of each role before the worker has run, so that the
first token of a member has permissions. Provisioning writes the first administrator's access
through the `admin` role. A set change later reaches these records through the worker. See
[provisioning](provisioning.md).

## Interfaces

| Interface | Reference |
|---|---|
| Events consumed | `PermissionSetCreated`, `PermissionSetUpdated`, `PermissionSetDeleted`, `TeamPermissionSetAssigned`, `TeamPermissionSetUnassigned`, `PrincipalPermissionSetAssigned`, `PrincipalPermissionSetUnassigned`. See [events](events.md). |
| Records read by other services | `RESOLVED_PERMISSIONS` of roles, users and teams, read by the pre-token Lambda and the custom authorizer. |
| Routes that change assignments | `POST` and `DELETE` on `/permissions/{psId}/users` and `/permissions/{psId}/teams`. See [permission sets](permission-sets.md). |

## Errors

The worker returns no response. A failure in resolving a principal raises, and EventBridge retries
the invocation twice before it routes the event to the dead-letter queue.

| Condition | Result |
|---|---|
| The event has no `tenant_id` | Warning; the event is dropped. |
| The event has no permission set and no principal | Warning and metric `UnhandledRoutedEvent`; the event is dropped. |
| A read or write on the table fails | The invocation fails; retry, then dead-letter queue. |

## Limits

| Limit | Value |
|---|---|
| Retries of the worker target | 2 |
| Keys per batch read of permission sets or resolved records | 100 |
| Expiry of a resolved-permissions record | None |

## Related

- [Permission sets](permission-sets.md)
- [Provisioning](provisioning.md)
- [Events](events.md)
- [Overview](overview.md)
- [Authentication and authorization](../../concepts/authentication-authorization.md)
- [Auth](../auth/overview.md)
