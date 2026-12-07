---
type: Domain Reference
title: Permissions events
description: The events the Permissions service publishes and consumes, how they are delivered, and which worker handles
  each.
status: draft
owners:
- media-platform
sources:
- id: permissions-events
  title: backend/src/permissions/domain/events.py
  resource: ../../../backend/src/permissions/domain/events.py
- id: permissions-services
  title: backend/src/permissions/domain/services.py
  resource: ../../../backend/src/permissions/domain/services.py
- id: resolve-worker
  title: backend/src/permissions/workers/resolve_team_permissions/handler.py
  resource: ../../../backend/src/permissions/workers/resolve_team_permissions/handler.py
- id: provision-worker
  title: backend/src/permissions/workers/provision_tenant/handler.py
  resource: ../../../backend/src/permissions/workers/provision_tenant/handler.py
- id: seed-permission-sets
  title: infra/custom_resources/seed_permission_sets/handler.py
  resource: ../../../infra/custom_resources/seed_permission_sets/handler.py
- id: permissions-construct
  title: infra/constructs/domain/permissions_service.py
  resource: ../../../infra/constructs/domain/permissions_service.py
- id: shared-event-groups
  title: layers/shared-utilities/python/shared_utilities/event_groups.py
  resource: ../../../layers/shared-utilities/python/shared_utilities/event_groups.py
---

# Permissions events

## Overview

The Permissions service publishes the permission-set and assignment events with source `media-lake.permissions`. Their classes
are in `backend/src/permissions/domain/events.py`. None of them has a schema under
`contracts/events/`, so the classes define the payloads. The service consumes its own events in the
resolve worker, and it consumes `TenantCreated` in the provision worker. Every `detail` is the
event's fields in snake_case, plus the shared envelope fields that `publish_event` adds, such as
`event_id`, `tenant_id` and `correlation_id`. The shared event transport groups the events of this source by
`permission_set_id` and `principal_id`.

## Delivery

- The service publishes after it has written the record. There is no outbox.
- A failed publish is caught and logged as a warning. The request still succeeds, and the affected
  principals keep their earlier resolved permissions until a later event; see
  [resolution](resolution.md#delivery).
- The resolve worker's target retries twice and then uses a dead-letter queue.

## Emitted events

| Event | Published when | Fields |
|---|---|---|
| `PermissionSetCreated` | A permission set is created. | `tenant_id`, `permission_set_id`, `name`, `metadata_grants_mutated` |
| `PermissionSetUpdated` | A permission set is updated or restored, or the deploy-time reconciliation re-applies a system set. | `tenant_id`, `permission_set_id`, `name`, `metadata_grants_mutated` |
| `PermissionSetDeleted` | A permission set is archived. | `tenant_id`, `permission_set_id`, `name` |
| `PrincipalPermissionSetAssigned` | A user or a team is assigned a set. | `tenant_id`, `principal_type`, `principal_id`, `permission_set_id` |
| `PrincipalPermissionSetUnassigned` | A user or a team is unassigned from a set. | `tenant_id`, `principal_type`, `principal_id`, `permission_set_id` |
| `TeamPermissionSetAssigned` | A team is assigned a set. Published in addition to `PrincipalPermissionSetAssigned`. | `tenant_id`, `team_name`, `permission_set_id` |
| `TeamPermissionSetUnassigned` | A team is unassigned from a set. Published in addition to `PrincipalPermissionSetUnassigned`. | `tenant_id`, `team_name`, `permission_set_id` |

`principal_type` is `USER` or `TEAM`. `metadata_grants_mutated` is `true` when a create carried
metadata grants or an update payload contained `metadataGrants`; it is `false` for a restore.
`PermissionSetDeleted`, and the `PermissionSetUpdated` that a restore publishes, carry an empty
`name`. The reconciliation publishes `PermissionSetUpdated` directly, with `tenant_id`,
`permission_set_id` and `performed_by` set to `system`.

The Audit service maps the source `media-lake.permissions` to the resource type `permission` when it
indexes events.

## Consumed events

| Event | Source | Handled by | Effect |
|---|---|---|---|
| `PermissionSetCreated`, `PermissionSetUpdated`, `PermissionSetDeleted` | `media-lake.permissions` | Resolve worker | Recomputes every principal of the set. |
| `TeamPermissionSetAssigned`, `TeamPermissionSetUnassigned` | `media-lake.permissions` | Resolve worker | Recomputes every principal of the set. |
| `PrincipalPermissionSetAssigned`, `PrincipalPermissionSetUnassigned` | `media-lake.permissions` | Resolve worker | Recomputes the one principal. |
| `TeamMemberAdded`, `TeamMemberRemoved`, `TeamPermissionsUpdated`, `TeamDeleted` | `media-lake.teams` | Resolve worker | No recomputation; records the metric `UnhandledRoutedEvent`. |
| `UserDeleted` | `media-lake.users` | Resolve worker | No recomputation; records the metric `UnhandledRoutedEvent`. |
| `TenantCreated` | `media-lake.tenants` | Provision worker | Seeds the tenant's system sets and first administrator. See [provisioning](provisioning.md). |

The contract of `TenantCreated` is `openwiki/contracts/tenant-created.md`. The Permissions service
is not registered as a consumer of any event in `contracts/consumers.json`.

## Related

- [Resolution](resolution.md)
- [Provisioning](provisioning.md)
- [Permission sets](permission-sets.md)
- [Overview](overview.md)
- [Architecture](architecture.md)
