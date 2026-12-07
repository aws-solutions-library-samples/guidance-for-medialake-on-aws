---
type: Domain Reference
title: Tenants events
description: The events the Tenants service publishes, their fields, how they are delivered, and which services react to them.
status: draft
owners:
- media-platform
sources:
- id: tenants-events
  title: backend/src/tenants/domain/events.py
  resource: ../../../backend/src/tenants/domain/events.py
- id: tenants-constants
  title: infra/constants/_services/tenants.py
  resource: ../../../infra/constants/_services/tenants.py
- id: shared-events
  title: layers/shared-utilities/python/shared_utilities/events.py
  resource: ../../../layers/shared-utilities/python/shared_utilities/events.py
- id: tenant-created-schema
  title: contracts/events/tenant-created.schema.json
  resource: ../../../contracts/events/tenant-created.schema.json
- id: tenant-deletion-requested-schema
  title: contracts/events/tenant-deletion-requested.schema.json
  resource: ../../../contracts/events/tenant-deletion-requested.schema.json
- id: tenants-stack
  title: infra/stacks/tenants_service_stack.py
  resource: ../../../infra/stacks/tenants_service_stack.py
---

# Tenants events

## Overview

The Tenants service publishes its events with source `media-lake.tenants`. It consumes one event: `ContentIndexReconciled`, from the Indexes service, which the activation worker reads.
`TenantCreated` and `TenantDeletionRequested` have a schema in `contracts/events/` and a
contract page. `TenantCreated` is documented in `openwiki/contracts/tenant-created.md`, and `TenantDeletionRequested` in
`openwiki/contracts/tenant-deletion-requested.md`. The other events are described by their
classes in `backend/src/tenants/domain/events.py`.

## Delivery

- Every event except `TenantActivated` is published from the route that made the change, after the write succeeded. `TenantActivated` is published by the activation worker after its conditional status write won. There
  is no outbox.
- Publishing is fire-and-forget. A transport error, or an entry the bus rejects, is logged at
  error level and counted on the `MediaLake/Events` `PublishFailed` metric. The request still
  succeeds, and the event is not retried by this service.
- A route that publishes two events publishes them in order: `TenantDeletionRequested` first,
  then `TenantDeleted`.
- The platform adds `event_id` and `timestamp` to every event, and `correlation_id` and
  `performed_by` when the request carries them. `performed_by` identifies the caller.
- Fields that name the actor are set on `TenantDeletionRequested` (`requested_by`),
  `TenantDeleted` (`deleted_by`), `MemberAdded` (`added_by`, only when an administrator adds the
  member), `MemberSuspended`, `MemberReactivated` and `MemberRemoved`. On the other tenant events and on
  `MemberRoleUpdated`, the actor fields (`created_by`, `updated_by`, `deactivated_by`,
  `reactivated_by`, `suspended_by` and `changed_by`) are empty strings.
- The event classes carry no `tenant_generation` field, which the two contract schemas list as a
  required detail field.

## Emitted events

| Event | Published when | Fields beyond the envelope | Contract |
|---|---|---|---|
| `TenantCreated` | A tenant is created. | `tenant_id`, `name`, `first_admin_email`, `first_admin_given_name`, `first_admin_family_name` | `tenant-created` |
| `TenantUpdated` | A tenant is renamed, or its limits, features or branding change. | `tenant_id`, `updated_fields` | — |
| `TenantDeactivated` | A tenant is deactivated. | `tenant_id` | — |
| `TenantSuspended` | A tenant is suspended. | `tenant_id` | — |
| `TenantReactivated` | A tenant is reactivated from `inactive` or `suspended`. | `tenant_id` | — |
| `TenantActivated` | A `provisioning` tenant becomes `active` once its three content index families are reconciled. Published by the activation worker, not by a route. | `tenant_id`, `provisioning_done` (the step names, sorted) | — |
| `TenantDeletionRequested` | A tenant deletion passes every check and the tenant record is deleted. | `tenant_id`, `requested_by`, `erasure_contract_version` (`1`) | `tenant-deletion-requested` |
| `TenantDeleted` | Published after `TenantDeletionRequested` for the same deletion. | `tenant_id`, `deleted_by` | — |
| `MemberAdded` | A member is added, or an invitation is accepted. | `tenant_id`, `user_id`, `role`, and `added_by` when an administrator adds the member | — |
| `MemberSuspended` | A membership is suspended. | `tenant_id`, `user_id`, `suspended_by` | — |
| `MemberReactivated` | A suspended membership is reactivated. | `tenant_id`, `user_id`, `reactivated_by` | — |
| `MemberRemoved` | A member is removed. | `tenant_id`, `user_id`, `removed_by` | — |
| `MemberRoleUpdated` | A member's role changes. | `tenant_id`, `user_id`, `previous_role`, `new_role` | — |

The service publishes no event when it sets a delegation posture.

## Consumed events

| Event | Source | Reaction |
|---|---|---|
| `ContentIndexReconciled` | `media-lake.indexes` | The activation worker records one provisioning step per index family. See [lifecycle](lifecycle.md). |

The rule delivers to a queue with a dead-letter queue, and the worker reports failed records for redelivery.

## Consumers

| Event | Reacting service | Reaction |
|---|---|---|
| `TenantCreated` | Permissions | Seeds the tenant's permission sets and resources, and creates its first administrator. |
| `TenantCreated` | Search | Seeds the tenant's default search profile. |
| Tenant lifecycle events: `TenantCreated`, `TenantDeactivated`, `TenantReactivated`, `TenantSuspended`, `TenantDeleted` | Entities | Maintains a projection of tenant status and provisions the tenant's face index. |
| `TenantDeletionRequested` | Users, Teams, Templates, Search, Entities, Agents, Indexes, Audit and the `/me` erasure worker | Each erases the data it holds for the tenant. |
| `MemberRemoved` | The `/me` erasure worker | Deletes the member's preferences for the tenant. |

The list names the services that subscribe through an EventBridge rule in the infrastructure
code. See [event-driven architecture](../../concepts/event-driven-architecture.md).

## Related

- [Overview](overview.md)
- [Lifecycle](lifecycle.md)
- [Membership](membership.md)
