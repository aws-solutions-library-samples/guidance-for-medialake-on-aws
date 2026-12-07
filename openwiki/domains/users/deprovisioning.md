---
type: Domain Topic
title: Users tenant deprovisioning
description: How the Users deprovision worker erases the users data of a deleted tenant, deletes
  orphaned identities and acknowledges the erasure.
status: draft
owners:
- media-platform
sources:
- id: users-deprovision-worker
  title: backend/src/users/workers/deprovision_tenant/handler.py
  resource: ../../../backend/src/users/workers/deprovision_tenant/handler.py
- id: users-repositories
  title: backend/src/users/infra/repositories.py
  resource: ../../../backend/src/users/infra/repositories.py
- id: users-events
  title: backend/src/users/domain/events.py
  resource: ../../../backend/src/users/domain/events.py
- id: users-stack
  title: infra/stacks/users_service_stack.py
  resource: ../../../infra/stacks/users_service_stack.py
- id: tenant-deletion-requested
  title: contracts/events/tenant-deletion-requested.schema.json
  resource: ../../../contracts/events/tenant-deletion-requested.schema.json
- id: erasure-verification
  title: backend/src/audit/domain/erasure_verification.py
  resource: ../../../backend/src/audit/domain/erasure_verification.py
---

# Users tenant deprovisioning

## Overview

When the Tenants service deletes a tenant, every service that holds tenant-scoped data erases its
own. The Users deprovision worker reacts to `TenantDeletionRequested` (contract
`openwiki/contracts/tenant-deletion-requested.md`) and removes the tenant's profile partitions
and memberships. It also deletes the Cognito identity of every person who belongs to no other
tenant. Each service runs its own worker on the same event; no service orchestrates the others.
The Audit service waits for an acknowledgement from each expected domain, `users` among them.

## Rules and behaviour

```mermaid
sequenceDiagram
    participant B as Event bus
    participant W as Deprovision worker
    participant T as users table
    participant C as Cognito user pool
    B->>W: TenantDeletionRequested
    W->>T: find orphans through the member index
    W->>C: delete each orphan identity
    W->>B: UserDeleted for each orphan
    W->>T: delete profile partitions of the tenant
    W->>T: delete memberships and active-tenant pointers
    W->>B: TenantDataErased
```

The diagram shows the order of the worker's steps: identities first, then the tenant's rows, then
the acknowledgement.

1. **Guards.** An event without `tenant_id` is logged and skipped (`TenantErasureSkipped`). The
   tenant `default` is never erased, and an event naming it is refused (`TenantErasureRefusedDefault`).
   A worker without a table name raises an error, so the retry and the dead-letter queue engage
   instead of leaving memberships behind.
2. **Find orphans.** The worker lists the tenant's members through the `GSI1` member index and
   keeps those whose memberships, in any status, are all in this tenant. This read happens before
   any membership row is removed, because a removed row drops the user out of the index and a retry
   could never find the identity again. A read error propagates; an unknown count is never treated
   as "orphaned".
3. **Delete orphan identities.** The worker deletes each orphan's Cognito user by `sub`. When
   Cognito has no user by that username, the worker looks up the username by `sub` with `ListUsers`,
   which finds a federated (SSO) user whose username is `{Provider}_{id}`, and deletes it. Only a
   UUID reaches the filter. An identity that is already gone is skipped and not counted. The worker
   attempts every orphan, then raises an error if any delete failed. The error stops the invocation
   before the memberships are erased and before the acknowledgement, so a retry still finds the
   members.
4. **Announce.** The worker publishes `UserDeleted` for every orphan, with `identity_deleted: true`
   and `deleted_by: tenant-deletion`, including orphans whose identity was already gone on a retry.
   Other services hold data about the person, such as the preferences in the Me service, and erase
   it on this event; their erasure is idempotent.
5. **Erase profile partitions.** The worker scans the `users` table with a filter on the partition
   key prefix `TENANT#{tenantId}#USER#` and deletes every match in batches. A scan is needed
   because a user removed from the tenant earlier keeps a partition although the membership row is
   gone. The prefix cannot match another tenant, because the tenant id is followed by `#`. The scan
   runs on the asynchronous path, never on a request.
6. **Erase memberships.** The worker deletes the membership row of every member in the index and
   clears an active-tenant pointer that still names the tenant. A pointer that names another
   tenant, because the person switched in the meantime, stays.
7. **Acknowledge.** The worker publishes `TenantDataErased` with `domain: users`,
   `memberships_deleted`, `principals_erased` and the `erasure_contract_version` of the request
   (default `1`).

Every step is idempotent, so redelivery is safe.

## Interfaces

- Trigger: an EventBridge rule on source `media-lake.tenants` and detail type
  `TenantDeletionRequested`.
- Events published: `UserDeleted` and `TenantDataErased`; see [events](events.md).
- Records: the membership, active-tenant and profile rows in [overview](overview.md#data-model).
- Permissions of the worker: read and write on the `users` table, `AdminDeleteUser` and
  `ListUsers` on the user pool, and publishing to the event bus.

## Errors

| Failure | Behaviour |
|---|---|
| The table name is not configured. | The worker raises an error. |
| The user pool id is not configured while orphans exist. | The worker raises an error before it deletes anything. |
| An orphan's identity delete fails. | The worker raises an error after trying every orphan. The rows stay. |
| A table read or write fails. | The error propagates. |

An error leaves the event to the retry paths: the rule target retries twice and then sends the
event to the worker's dead-letter queue, and a function error after two asynchronous retries goes to the same queue. A
depth alarm on that queue reports on the platform alarm topic.

## Limits

| Limit | Value |
|---|---|
| Rule target retries | 2 |
| Asynchronous invocation retries | 2 |

## Related

- [Overview](overview.md)
- [Administration](administration.md)
- [Events](events.md)
- [Tenants](../tenants/overview.md)
- [Me](../me/overview.md)
- [Audit](../audit/overview.md)
