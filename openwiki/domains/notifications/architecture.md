---
type: Domain Reference
title: Notifications architecture
description: The components of the Notifications service, how each function is triggered, the stores it uses, and code-derived structural facts.
status: draft
owners:
- media-platform
resource_refs:
- stack:NotificationsStack
- stack:NotificationsApiServiceStack
sources:
- id: notifications-stack
  title: infra/stacks/notifications_stack.py
  resource: ../../../infra/stacks/notifications_stack.py
- id: notifications-api-stack
  title: infra/stacks/notifications_api_service_stack.py
  resource: ../../../infra/stacks/notifications_api_service_stack.py
- id: buffered-subscription
  title: infra/constructs/data/buffered_subscription.py
  resource: ../../../infra/constructs/data/buffered_subscription.py
- id: managed-queue
  title: infra/constructs/core/managed_queue.py
  resource: ../../../infra/constructs/core/managed_queue.py
- id: api-handler
  title: backend/src/notifications/api/handler.py
  resource: ../../../backend/src/notifications/api/handler.py
- id: delivery
  title: backend/src/notifications/delivery.py
  resource: ../../../backend/src/notifications/delivery.py
provenance:
  extracted:
  - 'placeholder'
  inferred:
  - The components, triggers and stores of the Notifications service.
---

# Notifications architecture

## Components

```mermaid
flowchart LR
    client[Web application] --> gw[API Gateway]
    gw --> api[Notifications API function]
    api --> table[(notifications table)]
    api --> users[(users table, membership read)]
    api --> bus{{Event bus}}
    bus --> q1[Pipeline queue] --> b1[Pipeline bridge]
    bus --> q2[Agent execution queue] --> b2[Agent-execution bridge]
    bus --> q3[Agent interrupt queue] --> b2
    bus --> q4[Downloads queue] --> b3[Downloads bridge]
    bus --> q5[Reviews queue] --> b4[Reviews bridge]
    bus --> q6[Entity views queue] --> b5[Entity-views bridge]
    bus --> q7[Comment mention queue] --> b6[Comment-mention bridge]
    bus --> q8[Collection grants queue] --> b7[Collection-grants bridge]
    b1 --> table
    b2 --> table
    b3 --> table
    b4 --> table
    b5 --> table
    b6 --> table
    b7 --> table
    api --> del[delivery.deliver]
    b1 --> del
    b2 --> del
    b3 --> del
    b4 --> del
    b5 --> del
    b6 --> del
    b7 --> del
    del --> bus
    b6 --> teams[Teams API]
    b7 --> teams
    b2 --> teams
    bus --> ws[WebSocket transport]
```

The diagram shows the API function, the queue subscriptions and the bridge functions they feed, the
table they share, and the shared delivery step through which every producer publishes realtime
frames to the bus for the WebSocket transport.

`NotificationsStack` deploys the table, the queues and the bridge functions. The Notifications
API (`backend/src/notifications/api/`) is deployed by `NotificationsApiServiceStack` as one
function behind `/notifications` on the shared REST API, behind the single custom authorizer. The
root file `handler.py` re-exports the API handler. The API bundle excludes every `*_handler.py`
bridge module.

## Functions

| Function | Handler | Trigger |
|---|---|---|
| Notifications API | `handler.handler` | API Gateway, resource `notifications` |
| `{prefix}-{environment}-notification-pipeline-bridge` | `pipeline_bridge_handler.handler` | Queue of the `notification-pipeline-bridge` subscription |
| `{prefix}-{environment}-notification-agent-execution-bridge` | `agent_execution_bridge_handler.handler` | Queues of the `notification-agent-execution-bridge` and `notification-agent-interrupt-bridge` subscriptions |
| `{prefix}-{environment}-notification-downloads-bridge` | `downloads_bridge_handler.handler` | Queue of the `notification-downloads-bridge` subscription |
| `{prefix}-{environment}-notification-reviews-bridge` | `reviews_bridge_handler.handler` | Queue of the `notification-reviews-bridge` subscription |
| `{prefix}-{environment}-notification-entity-views-bridge` | `entity_views_bridge_handler.handler` | Queue of the `notification-entity-views-bridge` subscription |
| `{prefix}-{environment}-notification-comment-mention-bridge` | `comment_mention_bridge_handler.handler` | Queue of the `notification-comment-mention-bridge` subscription |
| `{prefix}-{environment}-notification-collection-grants-bridge` | `collection_grants_bridge_handler.handler` | Queue of the `notification-collection-grants-bridge` subscription |
| `{prefix}-{environment}-notification-integration-authorization-bridge` | `integration_authorization_bridge_handler.handler` | Queue of the `notification-integration-authorization-bridge` subscription |

The service has no scheduled worker, no stream consumer and no router function. The event
patterns, the batch settings and the retry policy of each subscription are in [bridges](bridges.md).

## Stores

| Store | Contents |
|---|---|
| `notifications` DynamoDB table | Notifications, claims, preferences and subscriptions, keyed by `PK` and `SK`, with the index `TypeIndex` on `GSI1PK` and `GSI1SK`. See [overview](overview.md#data-model). |
| Users table | One membership row per send, read with a strongly consistent `GetItem`. Owned by the Users service. |
| One main queue and one dead-letter queue per subscription | Buffered source events and records that exhausted their retries. |

The API stack refers to the table by its deterministic name and has no cross-stack reference to it.

## Related

- [Overview](overview.md)
- [Bridges](bridges.md)
- [Events](events.md)
- [API](api.md)

---

Every section from here to the end of the page is derived from the code by
`tools/knowledge/refresh_structural_facts.py` and is not edited by hand.

## Structural facts

<!-- generated:facts:begin -->
<!-- generated:facts:end -->
