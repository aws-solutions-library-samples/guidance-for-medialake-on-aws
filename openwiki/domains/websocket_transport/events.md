---
type: Domain Reference
title: WebSocket transport events
description: The RealtimePublishRequested event that the WebSocket transport consumes, how it is
  buffered and delivered, and the frames it writes to connections.
status: draft
owners:
- media-platform
sources:
- id: shared-events
  title: layers/shared-utilities/python/shared_utilities/events.py
  resource: ../../../layers/shared-utilities/python/shared_utilities/events.py
- id: envelope
  title: backend/src/websocket_transport/transport/envelope.py
  resource: ../../../backend/src/websocket_transport/transport/envelope.py
- id: fanout-handler
  title: backend/src/websocket_transport/ws/fanout_handler.py
  resource: ../../../backend/src/websocket_transport/ws/fanout_handler.py
- id: fanout
  title: backend/src/websocket_transport/transport/fanout.py
  resource: ../../../backend/src/websocket_transport/transport/fanout.py
- id: access-revocation
  title: backend/src/websocket_transport/ws/access_revocation.py
  resource: ../../../backend/src/websocket_transport/ws/access_revocation.py
- id: websocket-transport-stack
  title: infra/stacks/websocket_transport_stack.py
  resource: ../../../infra/stacks/websocket_transport_stack.py
---

# WebSocket transport events

## Overview

The service emits no events. It consumes two. `RealtimePublishRequested`, which any service
publishes through `publish_realtime` in `shared_utilities.events`, has no schema in
`contracts/events/`; this page and the envelope parser in `transport/envelope.py` define it. It
carries no examples, because its payload is defined by each publishing service.
`CollectionAccessChanged` is described [below](#consumed-event-collectionaccesschanged).

## Consumed event: `RealtimePublishRequested`

An EventBridge rule on the central bus matches events whose source starts with `media-lake.` and
whose detail type is `RealtimePublishRequested`, and sends them to the `realtime-fanout` queue.

| Detail field | Required | Meaning |
|---|---|---|
| `tenant_id` (or `tenantId`) | Yes | The tenant whose connections receive the message. |
| `message_type` (or `messageType`) | Yes | The wire `type` of the frame. |
| `channels` | Yes | A list of channels. Only the first 20 are read. An entry that is not a string or is malformed is skipped. |
| `payload` | No | An object. Any other value is replaced by an empty object. |
| `coalesce_key` (or `coalesceKey`) | No | Collapses bursts. See below. |
| `event_id`, `timestamp`, `correlation_id`, `performed_by` | Set by the publisher | Not read by the transport. |

`publish_realtime` publishes nothing when the bus is not configured, the tenant is empty or the
channel list is empty. An envelope that lacks the tenant, the message type or a list of channels
parses to no messages and is dropped without a metric.

## Delivery

```mermaid
sequenceDiagram
    participant P as Publishing service
    participant B as Event bus
    participant Q as realtime-fanout queue
    participant F as Fan-out function
    participant T as Connections table
    participant A as WebSocket API
    P->>B: RealtimePublishRequested
    B->>Q: Rule on source prefix and detail type
    Q->>F: Batch of up to 10 records
    F->>F: Parse, then coalesce
    F->>T: Subscribers of tenant and channel
    F->>A: Post frame to each connection
    A-->>F: Gone (410) for a closed connection
    F->>T: Remove that subscription
```

The diagram shows one batch: the function parses the envelopes, collapses keyed bursts, looks up
the subscribers of each channel in the event's tenant and posts a frame to each, removing
subscriptions whose connection is gone.

- **At least once, unordered.** A failed record is redelivered, and the whole record is fanned out
  again, so a connection can receive a frame twice. The transport does not order frames across
  records.
- **Coalescing.** Within one batch, messages that carry a `coalesce_key` keep only the latest one
  for each combination of channel, message type and key. Messages without a key are never
  collapsed. Survivors keep the position of their first occurrence.
- **No subscribers.** A message for a channel with no subscribers is dropped.
- **Frame.** The payload with `type` set to the envelope's message type, so a `type` field in the
  payload cannot override it, and `channel` set to the channel name. Subscribers filter on
  `channel`, because every mounted client receives every frame of its connection. The frame is
  serialized as JSON, with values that JSON cannot represent converted to strings.
- **Failures.** A retry is requested for a record when the subscription lookup of one of its
  messages raises, or a send to a live connection fails for a reason other than `GoneException`
  (throttling, timeouts, server errors). A connection that is gone is unsubscribed and not
  retried. A record whose messages were all coalesced away because a later message superseded
  them is not retried for those messages.
- **Expiry.** A message waits in the queue for at most 10 minutes. A record that fails three
  deliveries moves to the dead-letter queue, which keeps it 14 days.
- **Unreadable records.** A queue record whose body is not JSON is skipped and counted in
  `RealtimeEnvelopeUnreadable`. A record whose body has another detail type is skipped. A record
  whose body is valid JSON but not an object raises an error, which fails the invocation and
  returns every record of the batch to the queue.
- **Direct invocation.** An event passed to the function without `Records` is treated as one
  EventBridge event. A delivery failure then raises, so the invoker retries.

## Consumed event: `CollectionAccessChanged`

An EventBridge rule on the central bus matches source `media-lake.collections` and detail type
`CollectionAccessChanged` and sends the events to the `websocket-access-revocation` queue, which
has its own dead-letter queue and alarms. The access-revocation function reads the event's
`tenant_id`, `collection_id`, `version`, `pathVersion`, `status`, `owner`, `parent_id`, `path`,
`inherit` and `grants` (schema `contracts/events/collection-access-changed.schema.json`, registered
as `websocket-collection-realtime` in `contracts/consumers.json`) and removes the subscriptions of
the connections on `collections:collection:{collection_id}` whose user cannot read it any more. See
[Dropping a subscription when access falls](overview.md#dropping-a-subscription-when-access-falls).
The function emits no event and posts no frame to the connection it drops.

Records are handled one at a time. A malformed record, an ancestor row that is not projected yet
and a storage error are reported in `batchItemFailures`, redelivered and then dead-lettered.
Dropping a subscription is idempotent, so a replay is harmless. The function writes the metrics
`SubscriptionsDroppedOnRevocation`, `AccessRevocationMalformed` and `AccessRevocationFailed`.

## Producers

| Source domain | Channels |
|---|---|
| Notifications | `notifications:user:{userId}` |
| Pipelines | `executions:execution:{id}`, `executions:pipeline:{id}`, `executions:asset:{id}`, `executions:tenant:{tenantId}` and, when present, `executions:rungroup:{id}` and `executions:correlation:{id}` |
| Collections | `collections:collection:{id}`, `collections:tenant:{tenantId}` |
| Dashboard | `dashboard:user:{userId}` |
| Connectors | `connectors:tenant:{tenantId}`: frames `connector.queue_stats` and `connector.provisioning` |
| Comments (shared utilities) | `comments:{owner kind}:{owner id}`, for example `comments:asset:{assetId}`. The deployed subscription check denies every `comments:asset:{id}` subscription, so no client receives these frames. |

Subscription rules for each channel domain are in [overview](overview.md#subscription-authorization).

## Related

- [Overview](overview.md)
- [Architecture](architecture.md)
- [Event-driven architecture](../../concepts/event-driven-architecture.md)
