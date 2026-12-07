---
type: Domain Reference
title: Platform Ops events
description: The events the Platform Ops service publishes and the services that react to them.
status: draft
owners:
- media-platform
sources:
- id: escalator-handler
  title: backend/src/platform_ops/workers/dlq_escalator/handler.py
  resource: ../../../backend/src/platform_ops/workers/dlq_escalator/handler.py
- id: dlq-inbox-service
  title: backend/src/platform_ops/api/services/dlq_inbox.py
  resource: ../../../backend/src/platform_ops/api/services/dlq_inbox.py
- id: console-audit
  title: backend/src/platform_ops/api/services/audit.py
  resource: ../../../backend/src/platform_ops/api/services/audit.py
- id: observability-constants
  title: infra/constants/_services/observability.py
  resource: ../../../infra/constants/_services/observability.py
- id: platform-constants
  title: infra/constants/_services/platform.py
  resource: ../../../infra/constants/_services/platform.py
- id: consumers
  title: contracts/consumers.json
  resource: ../../../contracts/consumers.json
---

# Platform Ops events

## Overview

The Platform Ops service publishes its events with source `media-lake.platform`. None of them
has a schema in `contracts/events/`. Each is described by the class that publishes it. The
service consumes no events.

The EventBridge envelope carries the actor, the tenant and the correlation id, which
`publish_event` fills from the request context. The audit service records every platform event.
See [Audit](../audit/overview.md).

## Emitted events

| Event | Published when | Publisher |
|---|---|---|
| `DlqEventEscalated` | The escalator stores a dead-lettered message. | DLQ escalator |
| `DlqEventReplayed` | An operator replays a failed message. | Inbox replay |
| `DlqEventDiscarded` | An operator discards a failed message. | Inbox discard |
| `ServiceConsoleCommandExecuted` | A console preset or query ran or was rejected. | Console routes |

### DlqEventEscalated

| Field | Meaning |
|---|---|
| `event_id` | The failed message's event id. |
| `tenant_id` | The tenant, or `PLATFORM` when the failure has none. |
| `domain` | The domain that owns the dead-letter queue, or `unknown`. |
| `queue_name` | The dead-letter queue's name. |
| `error_code` | The classified error code. |
| `retryability` | `retryable` or `terminal`. |
| `severity` | `CRITICAL`, `HIGH`, `MEDIUM` or `LOW`. |
| `failure_path` | `processing` or `transport`. |
| `escalation_depth` | `0`. |

The event carries no payload. A reader that needs the message reads the failed-message store.
The escalator does not publish the event for a message that is itself a DLQ notification. See
[DLQ escalation](dlq-escalation.md).

### DlqEventReplayed

| Field | Meaning |
|---|---|
| `event_id` | The failed message's event id. |
| `tenant_id` | The tenant, or `PLATFORM`. |
| `domain`, `queue_name`, `error_code` | Copied from the item. |
| `replay_id` | The correlation id of the replay, also set on the sent message. |
| `modified` | True when the replay used an edited body. |

The event is published after a successful send, even when a concurrent discard has already
closed the item. See [DLQ inbox](dlq-inbox.md).

### DlqEventDiscarded

| Field | Meaning |
|---|---|
| `event_id` | The failed message's event id. |
| `tenant_id` | The tenant, or `PLATFORM`. |
| `domain`, `queue_name`, `error_code` | Copied from the item. |
| `reason` | The operator's reason, at most 500 characters. |

### ServiceConsoleCommandExecuted

| Field | Meaning |
|---|---|
| `service` | `opensearch`, `neptune` or `s3vectors`. |
| `command_type` | `preset` or `query`. |
| `summary` | The command, at most 500 characters. |
| `outcome` | `executed`, `rejected` or `error`. |
| `duration_ms` | Wall-clock time. |
| `mutation` | Whether the guard classified the command as a mutation. |

See [service consoles](service-console.md).

## Consumed events

The service consumes no events. These services react to its events.

| Event | Consumer | Effect |
|---|---|---|
| `DlqEventEscalated`, `DlqEventReplayed`, `DlqEventDiscarded` | Connectors queue-stats sampler | Takes a new sample of the connector queue and dead-letter depth. |
| Every event above | [Audit](../audit/overview.md) | Records the event. |

## Metrics

The escalator and the cost reconciler also emit CloudWatch metrics. See
[DLQ escalation](dlq-escalation.md) and [cost](cost.md).

## Examples

None of these events has a contract, so this page holds no generated examples.
