---
type: Domain Reference
title: Users events
description: The events the Users service publishes and consumes, how it delivers them, and which
  services react to them.
status: draft
owners:
- media-platform
sources:
- id: users-events
  title: backend/src/users/domain/events.py
  resource: ../../../backend/src/users/domain/events.py
- id: users-services
  title: backend/src/users/domain/services.py
  resource: ../../../backend/src/users/domain/services.py
- id: users-deprovision-worker
  title: backend/src/users/workers/deprovision_tenant/handler.py
  resource: ../../../backend/src/users/workers/deprovision_tenant/handler.py
- id: shared-events
  title: layers/shared-utilities/python/shared_utilities/events.py
  resource: ../../../layers/shared-utilities/python/shared_utilities/events.py
- id: tenant-deletion-requested
  title: contracts/events/tenant-deletion-requested.schema.json
  resource: ../../../contracts/events/tenant-deletion-requested.schema.json
- id: users-stack
  title: infra/stacks/users_service_stack.py
  resource: ../../../infra/stacks/users_service_stack.py
- id: permissions-service
  title: infra/constructs/domain/permissions_service.py
  resource: ../../../infra/constructs/domain/permissions_service.py
---

# Users events

## Overview

The Users service publishes its events with source `media-lake.users`. None of them has a schema
under `contracts/events/`, so the classes in `backend/src/users/domain/events.py` define the
payloads. The shared publisher adds the envelope fields `event_id`, `timestamp`, `correlation_id`
and `performed_by` to every payload, the last two when the request context carries them. The service consumes one event, `TenantDeletionRequested`,
whose contract is `openwiki/contracts/tenant-deletion-requested.md`.

## Delivery

- The service publishes each event after the change it describes has been written. There is no
  outbox.
- A failure to publish does not fail the request. The administration operations log a warning, and
  the shared publisher returns no event identifier when the bus is not configured or refuses the
  entry. A subscriber therefore cannot rely on receiving an event for every change.
- The API function and the deprovision worker each hold permission to publish to the shared
  event bus.

## Emitted events

| Event | Published when | Payload fields |
|---|---|---|
| `UserCreated` | An administrator creates a user. | `user_id`, `tenant_id`, `email`, `created_by` |
| `UserUpdated` | An administrator renames a user. | `user_id`, `tenant_id`, `updated_fields`, `updated_by` |
| `UserDeleted` | A user is deleted, or an orphan is removed by a tenant deletion. | `user_id`, `tenant_id`, `deleted_by`, `identity_deleted` |
| `UserEnabled` | An administrator enables a user. | `user_id`, `tenant_id`, `enabled_by` |
| `UserDisabled` | An administrator disables a user. | `user_id`, `tenant_id`, `disabled_by` |
| `UserPasswordReset` | An administrator resets a password, or re-sends an invitation. | `user_id`, `tenant_id`, `initiated_by` |
| `ProfileUpdated` | A person changes their display name. | `user_id`, `tenant_id`, `updated_fields` |
| `PasswordChanged` | A person changes their password. | `user_id`, `tenant_id` |
| `ActiveTenantChanged` | A person switches the active tenant. | `user_id`, `tenant_id`, `previous_tenant_id`, `new_tenant_id` |
| `TenantDataErased` | The deprovision worker finishes a tenant's erasure. | `tenant_id`, `domain`, `memberships_deleted`, `principals_erased`, `erasure_contract_version` |

Details that matter to a subscriber:

- `UserDeleted.identity_deleted` is `false` when only the tenant's rows were removed because the
  Cognito identity was already gone, and `true` when the identity was deleted. A subscriber that
  holds data about the person, not about the tenant, erases it only when the value is `true`.
- `UserUpdated.updated_fields` names Cognito attributes: `given_name` and `family_name`.
- `ActiveTenantChanged.tenant_id` is the tenant being entered. `previous_tenant_id` is empty when
  the person leaves the lobby.
- `TenantDataErased.domain` is `users`, and `erasure_contract_version` repeats the value of the
  request, `1` when the request has none.
- `UserDeleted` carries `deleted_by: tenant-deletion` when the deprovision worker publishes it.

## Consumed events

| Event | Source | Handled by | Effect |
|---|---|---|---|
| `TenantDeletionRequested` | Tenants | `deprovision_tenant` | Erases the tenant's users data. See [tenant deprovisioning](deprovisioning.md). |

## Subscribers

| Subscriber | Events | Effect |
|---|---|---|
| Permissions | `UserDeleted` | An observability rule that routes the event to the resolve-team-permissions worker. See [Permissions](../permissions/overview.md). |
| Me | `UserDeleted` | Erases the person's settings when `identity_deleted` is not `false`. See [Me](../me/overview.md). |
| Audit | Every event with a source that starts with `media-lake.` | Indexes the event into the audit and activity logs, with resource type `user` for this source. See [Audit](../audit/overview.md). |
| Audit erasure verification | `TenantDataErased` | Waits for the acknowledgement of the `users` domain among the expected domains. |

## Related

- [Overview](overview.md)
- [Architecture](architecture.md)
- [Tenant deprovisioning](deprovisioning.md)
