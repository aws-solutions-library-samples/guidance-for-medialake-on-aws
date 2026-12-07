---
type: Domain Topic
title: Teams lifecycle
description: How a team moves between active and deleted, what each state allows, and how a deleted tenant's teams are erased.
status: draft
owners:
- media-platform
sources:
- id: teams-services
  title: backend/src/teams/domain/services.py
  resource: ../../../backend/src/teams/domain/services.py
- id: teams-repositories
  title: backend/src/teams/infra/repositories.py
  resource: ../../../backend/src/teams/infra/repositories.py
- id: teams-deprovision
  title: backend/src/teams/workers/deprovision_tenant/handler.py
  resource: ../../../backend/src/teams/workers/deprovision_tenant/handler.py
- id: teams-construct
  title: infra/constructs/domain/teams_service.py
  resource: ../../../infra/constructs/domain/teams_service.py
---

# Teams lifecycle

## Overview

A team is created active. Deleting it is a soft delete: the row stays, a member's access through
the team stops, and the team can be restored until DynamoDB expires the row. When a tenant is
deleted, a worker erases all of the tenant's teams.

## Rules and behaviour

- `POST /teams` creates the team and adds the caller as its first member. When the add fails, the
  team is kept and the response carries `creatorMembershipFailed: true`.
- `DELETE /teams/<team_id>` sets `status` to `deleted`, records `deleted_at` and `deleted_by`,
  sets `scheduled_purge_at` and the time-to-live attribute `ttl` 90 days ahead, and removes the
  team identifier from the projection of every member. Member and administrator rows remain.
  The deletion is refused with `CANNOT_REMOVE_LAST_ADMIN` when it would leave the tenant without
  an active administrator.
- `POST /teams/<team_id>/restore` sets `status` to `active`, removes the four deletion attributes
  and adds the team identifier back to every member's projection.
- A deleted team is hidden from `GET /teams` unless `includeDeleted=true`, refuses new members
  with `NOT_FOUND`, and grants nothing, because the token issuer builds `custom:teams` from the
  projection. Reading and updating it by identifier still work.
- Soft deletion removes the team from projections one member at a time, after the status update.
  A failure part way leaves the team deleted with some projections still listing it.
- When `ttl` passes, DynamoDB removes the team row. Member and administrator rows in the
  partition remain. Tenant erasure finds teams through their team rows, so it does not remove
  those orphaned rows.
- The deprovision worker reacts to `TenantDeletionRequested` (see
  `openwiki/contracts/tenant-deletion-requested.md`). It lists every team of the tenant,
  including deleted teams, deletes every row in each team's partition, removes the member's-teams
  projection rows, and publishes `TenantDataErased` with the counts of teams and members deleted. The member count covers at most 1,000 members per team.
  The erasure is idempotent. An event without a tenant, or naming the `default` tenant, erases
  nothing and publishes nothing. A missing `TEAMS_TABLE_NAME` raises an error, so EventBridge
  retries and then dead-letters the event.

## States and transitions

```mermaid
stateDiagram-v2
    [*] --> active: create
    active --> deleted: delete
    deleted --> active: restore
    deleted --> [*]: ttl expires (team row only)
    active --> [*]: tenant erased
    deleted --> [*]: tenant erased
```

The diagram shows that a team is created active, moves between `active` and `deleted`, and
disappears when its time-to-live expires or when its tenant is erased.

| State | Meaning | Allowed operations |
|---|---|---|
| `active` | Listed, present in each member's projection. | Read, update, add and remove members, delete. |
| `deleted` | Hidden from default lists and absent from projections. | Read, update, remove members, restore. Restoring an active team raises `VALIDATION_ERROR`. |

## Errors

| Code | Condition |
|---|---|
| `NOT_FOUND` | The team does not exist, or a member is added to a deleted team. |
| `VALIDATION_ERROR` | Restore of a team that is not deleted. |
| `CANNOT_REMOVE_LAST_ADMIN` | Deletion would leave the tenant without an active administrator. |

## Limits

| Limit | Value |
|---|---|
| Soft-delete retention | 90 days |
| Members counted per team in `TenantDataErased` | 1,000 |
| Retries of the deprovision rule target | 2, then the dead-letter queue |

## Related

- [Overview](overview.md)
- [Events](events.md)
