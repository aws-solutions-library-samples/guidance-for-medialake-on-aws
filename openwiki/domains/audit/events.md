---
type: Domain Reference
title: Audit events
description: The events the Audit service publishes, the events it records or consumes, and how each is delivered.
status: draft
owners:
- media-platform
sources:
- id: audit-events
  title: backend/src/audit/domain/events.py
  resource: ../../../backend/src/audit/domain/events.py
- id: audit-erasure-verification
  title: backend/src/audit/domain/erasure_verification.py
  resource: ../../../backend/src/audit/domain/erasure_verification.py
- id: audit-deprovision
  title: backend/src/audit/workers/deprovision_tenant/handler.py
  resource: ../../../backend/src/audit/workers/deprovision_tenant/handler.py
- id: audit-stack
  title: infra/stacks/audit_service_stack.py
  resource: ../../../infra/stacks/audit_service_stack.py
- id: consumers
  title: contracts/consumers.json
  resource: ../../../contracts/consumers.json
- id: authorizer-audit-emitter
  title: backend/src/auth/custom_authorizer/audit_emitter.py
  resource: ../../../backend/src/auth/custom_authorizer/audit_emitter.py
---

# Audit events

## Overview

The Audit service publishes three events, all with source `media-lake.audit`, and records every
event that any service publishes with a source that starts with `media-lake.`. It consumes two
further events to run tenant erasure. All three published events have schemas in
`contracts/events/` (`fgac-denial`, `tenant-data-erased`, `tenant-erasure-verified`); their
classes in `backend/src/audit/domain/events.py` define them. Like every user-visible event on the
platform, each class declares its `activity` block (actor, action, resource, severity), which the
ingest worker flattens into the `activity-events` index.

## Emitted events

| Event | Published when | Detail fields | Event group |
|---|---|---|---|
| `FgacDenial` | OpenSearch refuses an activity search, an index write or a retry index write with an authorization error. | `tenant_id`, `domain` (`audit`), `action` (`search` or `index`), `resource_scope` (`activity-events` or `activity-event`), `outcome` (`DENY`), `reason` (`FGAC_DENY`) | None; each event is its own group. |
| `TenantDataErased` | The erasure worker has applied the erasure mode to a deleted tenant's audit data. | `tenant_id`, `domain` (`audit`), `action` (`erased` or `retained`), `records_deleted`, `erasure_contract_version` | The tenant |
| `TenantErasureVerified` | An erasure acknowledgement arrives and every expected domain has acknowledged the tenant. | `tenant_id`, `verified` (`true`), `acked_domains`, `missing_domains`, `erasure_contract_version` | The tenant |

`TenantErasureVerified` is published once for each acknowledgement that arrives after the set is
complete, so a repeated acknowledgement for a verified tenant publishes it again.
`erasure_contract_version` carries the value from the incoming event and `1` when the event has
none.

## Consumed events

| Event | Source | Handled by | Effect |
|---|---|---|---|
| Every event with source `media-lake.*` | Every service | `index_audit_events` | Writes the audit record and indexes it. Delivered through the `audit-ingest` queue. |
| Every event with source `media-lake.*` | Every service | `archive_audit_events` | Merges the event into the cold table. Delivered through the `audit-archive` queue. |
| `TenantDeletionRequested` | Tenants | `deprovision_tenant` | Applies the erasure mode and publishes `TenantDataErased`. Contract: `openwiki/contracts/tenant-deletion-requested.md`. |
| `TenantDataErased` | Each domain that holds tenant data | `deprovision_tenant` | Stores the acknowledgement and verifies the cascade. |

The service records the `AuthorizationDecision` events that the custom authorizer publishes with
source `media-lake.auth` like any other event. The authorizer publishes each decision once.
A publishing failure never changes the authorization outcome.

`contracts/consumers.json` registers the service as a consumer of `agent-audit-recorded`. The
service has no handler for that event. It arrives through the all-events rule like every other
event.

## Delivery

- **All-events rule.** A rule on the application bus matches `source = media-lake.*` and sends
  each event to both the `audit-ingest` queue and the `audit-archive` queue. Both queues are
  standard queues with a dead-letter queue. See [architecture](architecture.md).
- **Tenant required.** The ingest worker takes the tenant from `detail.tenant_id`, and the archiver
  takes it from the same key. An event without it is rejected: the ingest message fails and is
  retried until it is dead-lettered, and the archiver returns the message alone as a batch item failure and
  SQS dead-letters it after 20 deliveries in total.
- **Idempotence.** The audit table write is conditional on the key not existing. The OpenSearch
  documents use the event identifier as their identifier. The cold table write merges on
  `(tenant_id, event_id)`. A redelivered event therefore stores once.
- **Erasure cascade.** The rule `TenantErasureCascadeRule` matches `source = media-lake.*` with
  detail type `TenantDeletionRequested` or `TenantDataErased` and targets the erasure worker with
  three retry attempts and a dead-letter queue.
- **Self-delivery.** The worker's own `TenantDataErased` matches the cascade rule, so the service
  records its own acknowledgement the same way as any other domain's.

## Related

- [Overview](overview.md)
- [Architecture](architecture.md)
- [API](api.md)
- [Event-driven architecture](../../concepts/event-driven-architecture.md)
