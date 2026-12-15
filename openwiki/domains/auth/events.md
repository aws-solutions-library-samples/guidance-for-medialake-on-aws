---
type: Domain Reference
title: Auth events
description: The events the Auth service publishes, how they are delivered, and the events it consumes.
status: draft
owners:
- media-platform
sources:
- id: auth-events
  title: backend/src/auth/api/domain/events.py
  resource: ../../../backend/src/auth/api/domain/events.py
- id: auth-api-service
  title: backend/src/auth/api/domain/services.py
  resource: ../../../backend/src/auth/api/domain/services.py
- id: authorizer-audit-emitter
  title: backend/src/auth/custom_authorizer/audit_emitter.py
  resource: ../../../backend/src/auth/custom_authorizer/audit_emitter.py
- id: authorizer-handler
  title: backend/src/auth/custom_authorizer/handler.py
  resource: ../../../backend/src/auth/custom_authorizer/handler.py
- id: authorizer-severity-policy
  title: backend/src/auth/custom_authorizer/severity_policy.py
  resource: ../../../backend/src/auth/custom_authorizer/severity_policy.py
- id: shared-events
  title: layers/shared-utilities/python/shared_utilities/events.py
  resource: ../../../layers/shared-utilities/python/shared_utilities/events.py
- id: collection-access-handler
  title: backend/src/auth/workers/collection_access/handler.py
  resource: ../../../backend/src/auth/workers/collection_access/handler.py
- id: collection-access-mapper
  title: backend/src/auth/workers/collection_access/projection_mapper.py
  resource: ../../../backend/src/auth/workers/collection_access/projection_mapper.py
- id: collection-access-writer
  title: backend/src/auth/workers/collection_access/projection_writer.py
  resource: ../../../backend/src/auth/workers/collection_access/projection_writer.py
- id: consumers
  title: contracts/consumers.json
  resource: ../../../contracts/consumers.json
---

# Auth events

## Overview

The Auth service publishes four events, all with source `media-lake.auth`. Three describe the
lifecycle of an API key. The fourth records every decision of the custom authorizer. None has a
schema in `contracts/events/`; the classes in `backend/src/auth/api/domain/events.py` and the
emitter in `backend/src/auth/custom_authorizer/audit_emitter.py` define them.

The service consumes one event, `CollectionAccessChanged` (see [Consumed events](#consumed-events)).
The `auth-run-auth-projection` entry in `contracts/consumers.json`
registers the authorizer as a reader of the agent-run projection and of the access-resolver rows,
and lists no events.

## Emitted events

| Event | Published when | Detail fields |
|---|---|---|
| `ApiKeyCreated` | The API-key function stores a new key. | `tenant_id`, `key_id`, `name`, `key_prefix` |
| `ApiKeyRevoked` | The function revokes a key. It publishes again when the key is already revoked. | `tenant_id`, `key_id`, `name` |
| `ApiKeyRotated` | The function rotates a key. | `tenant_id`, `key_id` (the new key), `rotated_from` (the old key), `name` |
| `AuthorizationDecision` | The authorizer finishes a request, as an allow or a deny, subject to the severity floor. | See below. |

An `ApiKey*` event never carries the secret or its hash. The publisher adds the envelope fields
`event_id`, `timestamp`, `correlation_id` and `performed_by` (`user_id` for a person,
`service:{id}` or `api_key:{id}` for other principals).

`AuthorizationDecision` detail fields:

| Field | Content |
|---|---|
| `event_id`, `timestamp`, `correlation_id`, `request_id` | Identifiers of this decision, the request and the Lambda invocation. |
| `tenant_id` | The principal's tenant, or `unknown` when authentication failed. |
| `performed_by` | `{principal_type}:{principal_id}`, with `unknown` for both parts when authentication failed. |
| `event_type` | `AUTHORIZATION_DECISION`, or `AUTHENTICATION_FAILURE` when no principal was established. |
| `decision` | `Allow` or `Deny`. |
| `reasons` | The reasons for the decision, such as a missing permission or a Cedar policy result. |
| `principal_id`, `principal_type` | The caller. |
| `action` | The action derived from the method and path, such as `assets:read`. For an `AUTHENTICATION_FAILURE` event it is the literal `authenticate`. |
| `resource` | The method ARN of the request. |
| `severity` | `info`, `warning` or `critical`. |
| `duration_ms` | The authorizer's time for the request. |

## Consumed events

| Event | Source | Consumer | Effect |
|---|---|---|---|
| `CollectionAccessChanged` | `media-lake.collections` | `auth-collection-access`, registered as `auth-collection-access-projection` in `contracts/consumers.json`. | Writes the collection's resource row in the `authz-projection` table. |
| `TenantDeletionRequested` | `media-lake.tenants` | `auth-projection-erasure`, registered as `auth-projection-erasure` in `contracts/consumers.json`. | Deletes every row of the tenant from the `authz-projection` table, then publishes `TenantDataErased` (`domain = authz-projection`, `erasure_contract_version = 1`, `rows_deleted`; source `media-lake.auth`). |

An EventBridge rule on the shared bus delivers the event to a queue with a dead-letter queue, and
the worker reads it in batches of 10. The schema is
`contracts/events/collection-access-changed.schema.json`; the worker ignores fields it does not
know.

- **Ordering.** The worker writes with one conditional `PutItem` (in a transaction, see erased tenants below). The row is replaced only when
  the event's `version` is higher, or equal with a higher `pathVersion`. An older or repeated
  event fails the condition, is counted as `ProjectionStaleIgnored` and is acknowledged, so any
  delivery order and any replay converge on the newest row.
- **Purge.** An event with `status = purged` writes a tombstone and replaces any live row, whatever
  its version. Nothing replaces a tombstone afterwards, so a late event cannot bring the collection back.
- **Erased tenants.** The put runs in one transaction with a check that the tenant has no erased
  marker (`PK = TENANT_ERASED#{tenant}`, `SK = MARKER`). An event of an erased tenant writes nothing,
  is counted as `ProjectionErasedTenantDropped` and is acknowledged, so a late
  `CollectionAccessChanged` cannot recreate a row after the erasure.
- **Failures.** A malformed event, or a failed write, is reported as a batch item failure. SQS
  redelivers it, and after the retries it lands in the dead-letter queue, which the platform
  escalator records and alarms on. The worker does not discard it.
- **Metrics.** `ProjectionApplied`, `ProjectionStaleIgnored`, `ProjectionErasedTenantDropped`, `ProjectionMalformed`,
  `ProjectionWriteFailed` and `ProjectionLagMs` (event timestamp to write). Alarms: the lag at the
  99th percentile above 10 seconds, any malformed or failed event, the queue's age and the
  dead-letter queue.
- **A new resource type** adds a mapper to the registry in `projection_mapper.py` and its detail
  type to the rule pattern. The table, writer and queue do not change.

### Tenant erasure

The partition key of an `authz-projection` row has the tenant in the middle, so the table has a
tenant index, `TenantIndex` (hash `tenant_id`, range `PK`, keys only), and every row carries
`tenant_id` (the projection writer refuses a row without it). `auth-projection-erasure` first
writes the tenant's erased marker (see the consumer above; the marker has no `tenant_id`, so it is not
in the index and is never deleted), then pages through the index 100 keys at a time and deletes them. The index is the checkpoint: a deleted row
leaves it, so a run that stops (less than 20 seconds of the invocation left, or a storage error) is
reported as a failed item and the redelivery resumes with what is left. The acknowledgement is
published only when a query of the index returns nothing; a failed publish fails the record, and the
redelivery acknowledges again, which is safe. An event that is not a `TenantDeletionRequested` from
`media-lake.tenants`, or has no usable `tenant_id`, is never acknowledged: it fails and lands in the
dead-letter queue. The audit verifier waits for `authz-projection` (`EXPECTED_ERASURE_DOMAINS`).

## Delivery

- **API-key events.** The function publishes through `publish_event` after the write succeeds. A
  failed publish is logged and counted, and the request still succeeds, so an event can be missing
  after a stored change.
- **Authorization decisions.** The authorizer publishes one event for each decision through its own
  emitter, because it cannot load the shared layer. It sends to the bus named by `EVENT_BUS_ARN`
  through the EventsV2 client when the ARN names an EventsV2 bus. If that call raises and
  `EVENT_BUS_NAME` is set, it publishes on the classic bus instead. An entry that EventsV2
  rejects is logged and dropped. With no EventsV2 bus it uses the classic bus named by
  `EVENT_BUS_NAME`. When no bus is configured, nothing is published. A failure is
  logged at warning level and swallowed, so the decision and the response time do not depend on the
  bus. A decision can therefore be missing from the trail.
- **Event groups.** Each decision is its own EventsV2 group, with the group id `{tenant}:event:{event_id}`
  and a deduplication id derived from the source, the detail type and the event id, so that one
  undeliverable record does not hold back later decisions.
- **Severity floor.** A deny is at least `warning`. A permit is `warning` for the verbs `delete`,
  `manage`, `create` and `update`, and `info` otherwise. The verb is derived from the HTTP method (`read`, `create`, `update`, `delete`,
  `execute`), not from the route's permission. `AUDIT_SEVERITY_OVERRIDES` can map a verb to
  another level. `AUDIT_MIN_SEVERITY` (default `info`) suppresses events below its level. The
  structured `Audit event` log line is written for every decision regardless of the floor.
- **Recording.** The [Audit](../audit/overview.md) service records every event whose source starts
  with `media-lake.`, so it records all four events of this service.

## Related

- [Overview](overview.md)
- [Authorizer](authorizer.md)
- [API keys](api-keys.md)
- [Audit events](../audit/events.md)
