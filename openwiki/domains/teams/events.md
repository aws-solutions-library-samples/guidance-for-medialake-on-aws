---
type: Domain Reference
title: Teams events
description: The events the Teams service publishes and consumes, and how they are delivered.
status: draft
owners:
- media-platform
sources:
- id: teams-events
  title: backend/src/teams/domain/events.py
  resource: ../../../backend/src/teams/domain/events.py
- id: teams-services
  title: backend/src/teams/domain/services.py
  resource: ../../../backend/src/teams/domain/services.py
- id: teams-deprovision
  title: backend/src/teams/workers/deprovision_tenant/handler.py
  resource: ../../../backend/src/teams/workers/deprovision_tenant/handler.py
- id: permissions-construct
  title: infra/constructs/domain/permissions_service.py
  resource: ../../../infra/constructs/domain/permissions_service.py
- id: shared-events
  title: layers/shared-utilities/python/shared_utilities/events.py
  resource: ../../../layers/shared-utilities/python/shared_utilities/events.py
---

# Teams events

## Overview

The Teams service publishes its events to the application event bus with source
`media-lake.teams`. No JSON schema in `contracts/events/` describes them; the dataclasses in
`backend/src/teams/domain/events.py` define their fields. Every event also carries the envelope
that `publish_event` adds (event identifier, tenant and correlation fields).

## Published events

| Event | Published when | Fields |
|---|---|---|
| `TeamCreated` | A team is created. | `team_id`, `tenant_id`, `name`, `created_by` |
| `TeamUpdated` | A team update changes at least one field. | `team_id`, `tenant_id`, `updated_fields`, `updated_by` |
| `TeamDeleted` | A team is soft-deleted. | `team_id`, `tenant_id`, `deleted_by` |
| `TeamRestored` | A deleted team is restored. | `team_id`, `tenant_id`, `restored_by` |
| `TeamMemberAdded` | A user is added to a team. | `team_id`, `tenant_id`, `user_id`, `added_by` |
| `TeamMemberRemoved` | A user is removed from a team. | `team_id`, `tenant_id`, `user_id`, `removed_by` |
| `TeamPermissionsUpdated` | `PATCH /teams/<team_id>/permission-sets` succeeds. | `team_id`, `tenant_id`, `permission_set_ids`, `updated_by` |
| `TenantDataErased` | The deprovision worker finishes erasing a tenant's teams. | `tenant_id`, `domain` (`teams`), `teams_deleted`, `members_deleted`, `erasure_contract_version` |

A member removal publishes `TeamMemberRemoved` even when the user was not a member, and a
repeated member add publishes `TeamMemberAdded` again. A `PATCH /teams/<team_id>` that changes
`assignedPermissionSets` publishes `TeamUpdated`, not `TeamPermissionsUpdated`. Granting or
revoking a team administrator, and soft deletion's projection changes, publish nothing beyond the
events in the table.

## Delivery

- Publishing happens after the write succeeds. The service has no outbox. A failure to publish is
  logged as a warning and does not fail the request, so an event can be lost.
- The API function and the worker hold `events:PutEvents` on the application bus.

## Consumed events

| Event | Source | Handler |
|---|---|---|
| `TenantDeletionRequested` | `media-lake.tenants` | The deprovision worker erases the tenant's teams. Delivery retries twice, then goes to the worker's dead-letter queue. See `openwiki/contracts/tenant-deletion-requested.md`. |

## Consumers of the published events

| Consumer | Events | Effect |
|---|---|---|
| Audit service | All published events | Records each event in the audit table and indexes it; see `../audit/overview.md`. |
| Permissions resolve worker | `TeamMemberAdded`, `TeamMemberRemoved`, `TeamPermissionsUpdated`, `TeamDeleted` | The worker finds no permission-set identifier in the payload, records an `UnhandledRoutedEvent` metric and takes no other action. |

## Related

- [Overview](overview.md)
- [Lifecycle](lifecycle.md)
- [Architecture](architecture.md)
- [Audit](../audit/overview.md)
