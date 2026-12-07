---
type: Domain Topic
title: Platform Ops DLQ escalation
description: How the DLQ escalator records every dead-lettered message in the failed-message store, which fields it recovers, and how the store keys and converges items.
status: draft
owners:
- media-platform
sources:
- id: escalator-handler
  title: backend/src/platform_ops/workers/dlq_escalator/handler.py
  resource: ../../../backend/src/platform_ops/workers/dlq_escalator/handler.py
- id: escalation
  title: backend/src/platform_ops/domain/escalation.py
  resource: ../../../backend/src/platform_ops/domain/escalation.py
- id: tenant-attribution
  title: backend/src/platform_ops/domain/tenant_attribution.py
  resource: ../../../backend/src/platform_ops/domain/tenant_attribution.py
- id: queue-metadata
  title: backend/src/platform_ops/infra/queue_metadata.py
  resource: ../../../backend/src/platform_ops/infra/queue_metadata.py
- id: dlq-events-repository
  title: backend/src/platform_ops/infra/dlq_events_repository.py
  resource: ../../../backend/src/platform_ops/infra/dlq_events_repository.py
- id: dlq-events
  title: layers/shared-utilities/python/shared_utilities/dlq_events.py
  resource: ../../../layers/shared-utilities/python/shared_utilities/dlq_events.py
- id: error-taxonomy
  title: layers/shared-utilities/python/shared_utilities/error_taxonomy.py
  resource: ../../../layers/shared-utilities/python/shared_utilities/error_taxonomy.py
- id: escalator-construct
  title: infra/constructs/domain/dlq_escalator.py
  resource: ../../../infra/constructs/domain/dlq_escalator.py
- id: managed-queue
  title: infra/constructs/core/managed_queue.py
  resource: ../../../infra/constructs/core/managed_queue.py
---

# Platform Ops DLQ escalation

## Overview

One Lambda function, the DLQ escalator, consumes every managed dead-letter queue in the
platform. Each message that reaches a dead-letter queue is copied into the failed-message store
the moment it arrives, so that no unit of work disappears when SQS expires the message.

The escalator does not retry. SQS has already delivered the message as many times as the
queue's redrive policy allows. Retry is an operator action, taken from the [DLQ inbox](dlq-inbox.md)
with the payload in view.

```mermaid
flowchart LR
    q[Dead-letter queue] --> esc[DLQ escalator]
    esc --> tags[Queue tags]
    esc --> extract[Extract failure and tenant]
    extract --> upsert[Converging upsert]
    upsert --> store[(Failed-message store)]
    esc --> metrics[Metrics]
    esc --> bus{{DlqEventEscalated}}
```

The diagram shows the steps the escalator runs for each record: read the queue's tags, recover
the failure and the tenant, write one converging item, then emit metrics and one event.

## Rules and behaviour

### Wiring

Every dead-letter queue that `ManagedQueue` creates gets an event source mapping to the
escalator, unless the queue is declared without an escalator ARN. The mapping uses a batch size
of 10, reports batch item failures, and, on a standard queue, waits up to 5 seconds to fill a
batch. A FIFO queue has no batching window. The escalator's IAM grant covers every queue named
`{prefix}-{env}-*`, because the mappings live in many stacks.

The function runs with the background profile and a reserved concurrency of 10. It reads
`DLQ_EVENTS_TABLE` from its environment.

### Record flow

Each record in a batch goes through these steps in order.

1. **Resolve the queue.** The queue's ARN names its dead-letter queue. `QueueMetadataResolver`
   reads the queue's tags with `ListQueueTags` and caches the result per ARN for the life of the
   container. The tags give the domain (`medialake:domain`), the kind of dead-letter queue
   (`medialake:dlq-kind`) and the replay target (`medialake:replay-target`). The replay target
   is a queue name. The resolver builds its URL from the dead-letter queue's own region and
   account. If the tag lookup fails or the domain tag is missing, the domain is `unknown` and
   escalation continues.
2. **Extract the failure.** The pure function `extract_failure` recovers the error code, the
   dedupe key, the stored payload and the transport flag. See the tables below.
3. **Attribute the tenant.** `extract_tenant_id` returns the tenant or `None`.
4. **Classify.** The shared error taxonomy maps the error code to a failure class,
   retryability and severity. An absent or unknown code classifies as `UNKNOWN`, retryable,
   class `processing`.
5. **Upsert.** `DlqEventsRepository.upsert` writes the item.
6. **Emit.** The handler emits metrics, then publishes `DlqEventEscalated`.

Only the DynamoDB write can fail a record. An unparseable body, a missing code, an untagged
queue and an unresolvable replay target still produce a stored item. A failed write returns the
record in the batch item failures, and SQS delivers it again.

#### Error code

The first source that yields a non-empty value wins.

| Order | Source |
|---|---|
| 1 | The message attribute `error_code`, `errorCode` or `ERROR_CODE`. |
| 2 | A Lambda failure-destination envelope: `responsePayload.errorType`, then `errorCode`, then `error_code`. |
| 3 | `requestContext.condition` of that envelope. |

A top-level or `detail` error code in the body is never read as the failure code. When no source
yields a code, the code is absent and the taxonomy decides.

#### Dedupe key

The dedupe key decides item identity.

| Order | Source |
|---|---|
| 1 | The message attribute `dedupe_key` or `dedupeKey`. |
| 2 | The first non-empty business identifier in `detail`, then in the body: `storage_uri`, `storageUri`, `asset_id`, `assetId`, `entity_id`, `entityId`, `s3_key`, `object_key`, `objectKey`, `id`. |
| 3 | A canonical JSON encoding of the body, with sorted keys and compact separators. |
| 4 | The raw body, or `EMPTY_MESSAGE` for an empty body. |

The SQS message id is never used, because every delivery has a new one.

#### Tenant attribution

| Order | Source |
|---|---|
| 1 | The message attributes `tenant_id` or `tenantId`, in the raw SQS shape or flattened. |
| 2 | `detail.tenant_id` or `detail.tenantId`. |
| 3 | The same keys at the top level of the body. |
| 4 | A breadth-first search of the body for either key, to a depth of 6 and 512 nodes. |

The values `none` and `null`, and empty or whitespace strings, are rejected. The service never infers a tenant from the queue name or
the domain. With no tenant, the item is stored under the partition `PLATFORM`.

#### Payload and transport

The stored payload is the raw body. A body over 128 KB (`MAX_STORED_PAYLOAD_BYTES`) is cut at
that byte count, decoded with undecodable bytes ignored, and flagged `payload_truncated`. A
truncated item cannot be replayed.

A record whose message attributes include `RULE_ARN` is an EventBridge rule-target delivery
failure. It is stored with `failure_path` `transport`, and with `rule_arn` and `target_arn`. All
other records have `failure_path` `processing`. Binary attributes are dropped, and the rest are
flattened to strings.

### Key scheme

| Attribute | Value |
|---|---|
| `PK` | `TENANT#{tenantId}`, or `PLATFORM` when there is no tenant. |
| `SK` | `DLQEVENT#{domain}#{failureClass}#{sha256 of the dedupe key}`. |
| `GSI1PK`, `GSI1SK` | `STATUS#{status}`, and the first-seen time. Lists every tenant's items in one status, oldest first. |
| `GSI2PK`, `GSI2SK` | `DOMAIN#{domain}`, and the first-seen time. |
| `GSI3PK`, `GSI3SK` | `GROUP#{domain}#{errorCode}`, and the first-seen time. Collapses one failure signature. |
| `ttl` | First-seen time plus 90 days. |

The same failure always maps to the same item. A group is a view over items and is not stored as
its own record.

### Converging upsert

`upsert` is one `update_item`, so the escalator and any other writer converge on one item.

- Identity and creation fields are set once: the index keys `GSI1PK` to `GSI3SK`, `tenant_id`,
  `domain`, `dedupe_key`, `failure_class`, `first_seen_at`, `ttl`, `dlq_kind` and `status`. A redelivery
  therefore cannot move a discarded or resolved
  item back to `pending`, and it does not extend the time-to-live.
- Fields of the latest delivery are overwritten: `error_code`, `retryability`, `severity`,
  `queue_name`, `source_dlq_arn`, `replay_target_url`, `taxonomy_version`, `last_seen_at`,
  `original_message`, `message_attributes`, `payload_truncated`, `failure_path`, `rule_arn`,
  `target_arn` and `message_group_id`.
- `attempt_count` increments, and an entry is appended to `retry_history`. An entry carries the
  time, the error code and the retryability.

`message_group_id` is the record's SQS `MessageGroupId`, so that a replay to a FIFO queue
rejoins its group. An item is first written with `status` `pending`.

### Announcement

After the write, the handler emits these metrics: `DlqEventEscalated`, a raw-EMF
`DlqEventEscalatedByQueue` on the dimension sets (`Domain`, `Queue`) and (`Domain`, `Queue`,
`FailurePath`), `DlqEventUnattributed` when there is no tenant, and `DlqEventPayloadTruncated`.
It then publishes the event `DlqEventEscalated` with the event id, tenant, domain, queue name,
error code, retryability, severity and failure path. The event carries no payload. An
unattributed failure is published with tenant `PLATFORM`.

`publish_event` suppresses its own failures, so a failed announcement does not fail the record.

The handler does not announce a message that is itself a DLQ notification: a body whose source is
`media-lake.platform` and whose detail type starts with `DlqEvent`, or whose `detail` has an
`escalation_depth` of 1 or more. The item is still stored, and the metrics are still emitted for it.
Only the event is withheld. This stops a failed announcement from producing another announcement.

### Dead-letter queue alarms

`ManagedQueue` adds alarms to each dead-letter queue. The depth alarm always exists. The
escalation alarm exists only when the queue has an alarm topic, and both notify that topic.

| Alarm | Condition |
|---|---|
| `{queue}-escalated` | The `DlqEventEscalatedByQueue` sum for the queue exceeds 0 in a minute. |
| Depth alarm | The oldest message in the dead-letter queue is older than the escalator's visibility timeout plus a 60 second grace, which is 360 seconds, in one 5 minute period. |

The escalation alarm reports a failure that arrived. The depth alarm backs it up for an
escalator that has stopped. Dead-letter queues keep messages for 14 days by default.

## Interfaces

The escalator has no HTTP surface. It is invoked by SQS. Its output is the failed-message store,
read by the [DLQ inbox](dlq-inbox.md), and the event `DlqEventEscalated`. See [events](events.md).

## Limits

| Limit | Value |
|---|---|
| Stored payload | 128 KB. |
| Batch size | 10 records. |
| Batching window | 5 seconds, standard queues only. |
| Reserved concurrency | 10. |
| Item time-to-live | 90 days from the first write. |
| Tenant search | Depth 6, 512 nodes. |

## Related

- [DLQ inbox](dlq-inbox.md)
- [Overview](overview.md)
- [Events](events.md)
- [Event-driven architecture](../../concepts/event-driven-architecture.md)
