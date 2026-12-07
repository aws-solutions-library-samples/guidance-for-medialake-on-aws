---
type: Domain Overview
id: domain-websocket-transport
title: WebSocket transport
description: The WebSocket transport keeps authenticated browser connections open, authorizes
  channel subscriptions, and delivers realtime messages published by any service to the
  connections subscribed to their channels.
status: draft
owners:
- media-platform
resource_refs:
- stack:WebsocketTransportStack
sources:
- id: backend-src-websocket-transport
  title: backend/src/websocket_transport
  resource: ../../../backend/src/websocket_transport
- id: websocket-transport-stack
  title: infra/stacks/websocket_transport_stack.py
  resource: ../../../infra/stacks/websocket_transport_stack.py
- id: websocket-api-construct
  title: infra/constructs/edge/websocket_api.py
  resource: ../../../infra/constructs/edge/websocket_api.py
- id: shared-events
  title: layers/shared-utilities/python/shared_utilities/events.py
  resource: ../../../layers/shared-utilities/python/shared_utilities/events.py
- id: managed-queue
  title: infra/constructs/core/managed_queue.py
  resource: ../../../infra/constructs/core/managed_queue.py
---

# WebSocket transport

## Purpose

The WebSocket transport is the realtime push channel of Media Lake. It terminates WebSocket
connections from the web application, records which typed channels each connection watches, and
delivers every `RealtimePublishRequested` message to the connections subscribed to its channels.
The transport knows nothing about the content of a message: a service that wants to push live
updates publishes an envelope and adds no code here, except for a subscription check when its
channel addresses a single resource.

## Responsibilities

The service owns:

- the WebSocket API with its `$connect`, `$disconnect` and `$default` routes, and the `$connect`
  token authorizer;
- the `websocket-connections` table: connections, the user-to-connection map and channel
  subscriptions;
- subscription authorization, through the generic tenant rule and one hook per channel domain;
- parsing and validation of the publish envelope, coalescing of bursts, and the delivery of each
  frame to the subscribed connections;
- cleanup of connections and subscriptions that have gone away;
- the SSM parameters that publish the WebSocket endpoint and API identifier.

It does not own:

| Concern | Owner |
|---|---|
| The content, scope and timing of a message | The publishing service, through `publish_realtime` in `shared_utilities.events`. |
| Per-user notification state and the notification inbox | [Notifications](../notifications/overview.md) |
| Execution progress that is pushed to `executions:*` channels | [Pipelines](../pipelines/overview.md) |
| Collection and dashboard data behind `collections:*` and `dashboard:*` channels | [Collections](../collections/overview.md), [Dashboard](../dashboard/overview.md) |
| The browser side of the socket: one shared connection and reference-counted channel subscriptions | The web application, see [frontend architecture](../../concepts/frontend-architecture.md) |
| User identity and the `custom:tenant_id` claim | [Auth](../auth/overview.md) |

## Key concepts

| Term | Meaning |
|---|---|
| Connection | One open WebSocket, identified by the API Gateway connection identifier and bound to a user and a tenant. |
| Channel | A typed address `{domain}:{scope}:{id}`. The identifier segment may contain colons. A string with fewer than three non-empty segments is malformed. |
| Subscription | A connection's registration on a channel, stored under the connection's tenant. |
| Tenant channel | A channel whose scope is `tenant`, such as `connectors:tenant:{tenantId}`. Any connection of that tenant may subscribe. |
| Subscribe-authorizer hook | A function registered for one channel domain that decides whether a connection may subscribe to a channel of that domain. |
| Envelope | The `RealtimePublishRequested` event: a tenant, a list of channels, a message type, a payload and an optional coalesce key. See [events](events.md). |
| Frame | The JSON message written to a connection: the payload with the envelope's `type` and the `channel` added. |
| Coalesce key | A producer-supplied key that makes later messages replace earlier ones for the same channel and type within one delivery batch. |

The tenant model is described in [tenancy](../../concepts/tenancy.md).

## Architecture

```mermaid
flowchart LR
    browser[Web application] -- token --> auth[Token authorizer]
    browser -- connect, subscribe, heartbeat --> apigw[WebSocket API]
    apigw --> routes[Route functions]
    routes --> table[(websocket-connections)]
    routes -. read for authorization .-> domains[(Collections table)]
    producers[Publishing services] -- RealtimePublishRequested --> bus{{Event bus}}
    bus --> queue[[realtime-fanout queue]]
    queue --> fanout[Fan-out function]
    fanout --> table
    fanout -- post to connection --> apigw
    apigw -- frames --> browser
```

The diagram shows the browser's connection path through the API and the route functions, the
collections table that the subscription check reads, and the delivery path from a publishing service through the event bus and the buffering queue to the
fan-out function and back out through the API.

The route functions and the fan-out function share one code package. The routes run on the API
Gateway events; the fan-out function runs on the SQS buffer. See [architecture](architecture.md).

## Data model

All records live in one DynamoDB table, `websocket-connections`, with string keys `PK` and `SK`
and a time-to-live attribute `ttl`. Four row shapes exist.

```mermaid
erDiagram
    CONNECTION ||--o| USER_CONNECTION : "reverse map"
    CONNECTION ||--o{ CONNECTION_CHANNEL : "subscribed to"
    CONNECTION ||--o{ CHANNEL_MEMBER : "listed on"
    CONNECTION {
        string partition_key PK "CONN#connectionId"
        string SK "META"
        string user_id
        string tenant_id
        string connected_at
        string last_heartbeat
        number ttl
    }
    USER_CONNECTION {
        string partition_key PK "USER#userId"
        string SK "CONN#connectionId"
        string connection_id
        string tenant_id
        string connected_at
        number ttl
    }
    CONNECTION_CHANNEL {
        string partition_key PK "CONN#connectionId"
        string SK "SUBCHANNEL#channel"
        string channel
        string tenant_id
    }
    CHANNEL_MEMBER {
        string partition_key PK "CHANNEL#tenantId#channel"
        string SK "CONN#connectionId"
        string connection_id
        string tenant_id
        string channel
    }
```

The diagram shows the four row shapes and that each connection owns one metadata row, one
user-map row and one pair of rows per subscription.

| Row | Written by | Read by |
|---|---|---|
| `CONN#{id}` / `META` | `$connect`; `last_heartbeat` updated by the `heartbeat` action | `$disconnect`, to find the user |
| `USER#{userId}` / `CONN#{id}` | `$connect` | Nothing at runtime. `ConnectionRepository.get_user_connections` queries it, and no handler calls that method. |
| `CHANNEL#{tenantId}#{channel}` / `CONN#{id}` | `subscribe` | The fan-out function, by querying the partition. |
| `CONN#{id}` / `SUBCHANNEL#{channel}` | `subscribe` | `$disconnect`, to find the subscriptions to remove. |

- **Tenant isolation is in the key.** The channel partition includes the tenant of the
  authenticated connection, and the fan-out function queries it with the tenant of the event.
- **Retention.** The metadata and user-map rows carry a `ttl` of 24 hours after connection. The
  subscription rows carry none. A heartbeat does not extend the `ttl`. `$disconnect` deletes the metadata row, the user-map row and every
  subscription pair; the fan-out function deletes a channel's subscription pair when sending to
  its connection fails with `GoneException`.
- **Heartbeat on an unknown connection.** The `heartbeat` action is an unconditional update. A
  heartbeat for a connection whose metadata row has expired or been removed creates a row that
  holds only `last_heartbeat`, with no `ttl`, user or tenant, and nothing removes it.
- **Table settings.** On-demand billing, point-in-time recovery with a 30-day window, an
  AWS-managed encryption key, no secondary indexes and no stream. The removal policy is `DESTROY`, and deletion protection is on in `prod` and `production`.
- **Readers.** Only the transport's own functions read or write the table. Other services reach
  it through the event envelope, not through the table.

## Interfaces

| Interface | Reference |
|---|---|
| WebSocket routes and client messages | The section below |
| Published event | [Events](events.md) |
| HTTP API | None. The service has no HTTP routes and defines no permissions in `route_permissions.py`. |
| Error codes | None in the platform catalog. Route failures return the status codes below. |

The `$connect` route requires the `token` query-string parameter. The `$default` route accepts a
JSON object body whose `type` (or, when `type` is absent, `action`) selects the message:

| Message | Body | Effect | Responses |
|---|---|---|---|
| `heartbeat` | `{"type": "heartbeat"}` | Sets `last_heartbeat` on the connection row. | `200` |
| `subscribe` | `{"type": "subscribe", "channel": "<channel>"}` | Authorizes the channel and records the subscription. Repeating it is harmless. | `200`; `400` `Missing channel`; `403` `Forbidden` |
| `unsubscribe` | `{"type": "unsubscribe", "channel": "<channel>"}` | Removes the subscription. | `200`; `400` `Missing channel` |
| Other | Any | Calls the hook registered with `register_action` for that name. No hook is registered. | `400` `Unknown message type` |

A body that is a string that is not valid JSON returns `400` `Invalid JSON`. A body that is JSON but
not an object returns `400` `Invalid message`. An event with a null body is not handled: the
function raises an error instead of returning a status. An event with no body is treated as an
empty object and returns `400` `Unknown message type`. The `$connect` route returns `401` `Unauthorized` when the
authorizer context carries no user identifier.

The server pushes frames only; there is no acknowledgement message and nothing on the socket
publishes events. A notification's read state changes through the notifications HTTP API.

### Subscription authorization

`authorize_subscription` runs for every `subscribe` and returns a boolean:

1. A malformed channel is denied.
2. A connection without a tenant is denied.
3. A channel with scope `tenant` is allowed when its identifier equals the connection's tenant,
   for any domain, and denied otherwise.
4. Any other channel is passed to the hook registered for its domain. A domain without a hook is
   denied.

The tenant and user come from the authorizer context of the connection, never from the message.
The registered hooks:

| Domain | Allowed scopes | Rule |
|---|---|---|
| `executions` | `execution`, `pipeline`, `asset`, `tenant`, `rungroup`, `correlation` | Any authenticated member of the tenant. A connection only receives its own tenant's events. |
| `dashboard` | `user` | The channel identifier equals the connection's user. |
| `notifications` | `user` | The channel identifier equals the connection's user. |
| `collections` | `collection` | The collection's core row exists in the connection's tenant, its status is `active` or absent, and the user is its owner or holds a user share that has not expired. Access that exists only through team ownership or a team share is not evaluated and denies. A table lookup error denies. |
| `comments` | `asset` | The asset's core row exists in the connection's tenant. A table lookup error denies. The deployment does not set `ASSETS_TABLE_NAME`, so every subscription to a `comments:asset:{id}` channel is denied. |

A `tenant`-scope channel of the `collections` and `executions` domains is allowed by step 3
before the hook runs.

## Configuration

The service has no deploy configuration block in `infra/config/models/yaml_models.py`. Its
settings are set in the stack code. The API is named `{prefix}-{env}-notifications-ws`.

| Setting | Value | Applies to |
|---|---|---|
| `CONNECTIONS_TABLE` | Name of the `websocket-connections` table | Route functions and fan-out function |
| `WEBSOCKET_ENDPOINT` | The `wss://` endpoint, rewritten to `https://` for posting frames | Fan-out function |
| `COLLECTIONS_TABLE_NAME` | The collections table, set only when its SSM parameters exist at synthesis time | `$default` function |
| `ASSETS_TABLE_NAME` | Read by the `comments` hook. The stack does not set it and grants no read on the assets table to the `$default` function, so the hook denies every subscription to a comments channel. | `$default` function |
| `COGNITO_USER_POOL_ID`, `COGNITO_REGION` | The pool that issues the tokens | Token authorizer |
| `POWERTOOLS_SERVICE_NAME` | `ws-connect`, `ws-disconnect`, `ws-default`, `realtime-fanout` | Each function |
| `POWERTOOLS_METRICS_NAMESPACE` | `MediaLake/Notifications` on the route functions; `{prefix}/WebsocketTransport` on the fan-out function | Each function |

The route functions also receive `NOTIFICATIONS_TABLE_NAME`, and the connect function receives
`CONNECTION_TTL_HOURS`. No transport code reads either; the 24-hour time-to-live is defined in
`ws/connections.py`.

When the collections table parameters are absent, the transport deploys without them and the
`collections` hook denies each subscription to a `collections:collection:{id}` channel.

The stack publishes two SSM parameters under the notifications path so existing consumers keep
their lookups: `/{prefix}/{env}/notifications/websocket-endpoint` (the endpoint with the stage
name) and `/{prefix}/{env}/notifications/websocket-api-id`. The table's own parameters
`/{prefix}/{env}/websocket-transport/table-name` and `/{prefix}/{env}/websocket-transport/table-arn`
name and identify the connections table. The stack outputs `WebSocketEndpoint` and
`ConnectionsTableName`.

## Dependencies

| Calls | For |
|---|---|
| DynamoDB `websocket-connections` | Connections, user map and subscriptions. |
| DynamoDB collections table (read) | The `collections` hook. |
| API Gateway Management API | Posting frames to connections. |
| Cognito user pool JWKS | Verifying the signature of the connection token. |
| EventBridge central bus, SQS | Receiving `RealtimePublishRequested`. |

| Called by | For |
|---|---|
| The web application | Connecting, subscribing and heartbeats. |
| [Notifications](../notifications/overview.md) | Pushing to `notifications:user:{userId}`. |
| [Pipelines](../pipelines/overview.md) | Pushing to `executions:*` channels. |
| [Collections](../collections/overview.md) | Pushing to `collections:*` channels. |
| [Dashboard](../dashboard/overview.md) | Pushing to `dashboard:user:{userId}`. |
| [Connectors](../connectors/overview.md) | Pushing queue statistics to `connectors:tenant:{tenantId}`. |
| Comments in shared utilities | Pushing to `comments:{owner kind}:{owner id}`. |

## Security and tenancy

- **Authentication.** The token authorizer accepts a Cognito access token only. It requires an
  RS256 signature that verifies against the pool's JWKS, the pool's issuer and an unexpired
  token, and rejects other algorithms, tokens without a key identifier, ID tokens and tokens
  without a `sub`. Any failure denies the connection.
- **Identity.** The authorizer context carries `userId` (the `sub` claim), `email` and `tenantId`
  (the `custom:tenant_id` claim). The routes use this context and never a value from a client
  message. A connection whose token has no tenant claim connects, but cannot subscribe to
  anything.
- **Isolation.** A subscription is stored under the connection's tenant, and delivery looks up
  subscribers by the tenant of the event. A subscription cannot receive another tenant's frames
  even when its hook allows the channel.
- **Payload scope.** The fan-out function delivers each payload as the producer built it. The
  producer is responsible for placing only data a subscriber of that channel may read.
- **Data handled.** Connection and user identifiers, tenant identifiers and channel names. Frame
  contents are not stored.
- **Encryption.** The table uses an AWS-managed key. The fan-out queue and its dead-letter queue
  use SQS-managed encryption and accept TLS connections only. Clients connect over `wss`.
- **IAM boundary.** The three route functions share one execution role. It has read and write on
  the connections table and read on the collections table. The fan-out function has read and
  write on the connections table and `execute-api:ManageConnections` on `POST` of the
  `@connections` resources of this API's stage. The authorizer function has no table access.

## Limits

| Limit | Value |
|---|---|
| Channels accepted from one envelope | 20; further channels are ignored. |
| Messages per fan-out invocation | Up to 10 queue records. |
| Request throttle, all routes | 1,000 requests per second, burst 500. |
| Request throttle, `$default` | 100 requests per second, burst 50. |
| Connection row time-to-live | 24 hours. |
| Route function timeout and memory | 60 seconds, 256 MB. |
| Fan-out function timeout and memory | 60 seconds, 256 MB. |
| Authorizer timeout and memory | 10 seconds, 256 MB. |
| Fan-out queue retention | 10 minutes. |
| Fan-out queue visibility timeout | 60 seconds. |
| Fan-out queue deliveries before dead-lettering | 3. |
| Dead-letter queue retention | 14 days. |

## Operations

- **Metrics.** The route functions emit `WebSocketConnections`, `WebSocketDisconnections`,
  `WebSocketHeartbeats` and `ChannelSubscriptionsCleaned` in the `MediaLake/Notifications`
  namespace. The fan-out function emits `RealtimeEnvelopeMessages`, `RealtimeCoalescedDropped`,
  `RealtimeDeliveryFailed` and `RealtimeEnvelopeUnreadable` in `{prefix}/WebsocketTransport`.
- **Alarms.** The fan-out queue's dead-letter queue raises
  `{prefix}-{env}-realtime-fanout-dlq-depth` when a message has been there longer than 360
  seconds, and `{prefix}-{env}-realtime-fanout-dlq-escalated` when the escalator records a
  message from it in the failed-message store. Both publish to the platform alarm topic.
- **Logs.** The functions log to `/aws/lambda/{prefix}-{env}-ws-authorizer`, `-ws-connect`,
  `-ws-disconnect`, `-ws-default` and `-realtime-fanout`. The stage's access log is
  `/aws/apigateway/{prefix}-{env}-notifications-ws-access`.
- **Tracing.** The route functions and the fan-out function have active tracing.
- **Ordering of deployment.** The stack depends on the API stack, because the stage's access
  logging needs the account-level API Gateway logging role that only the API stack creates.

## Related

- [Events](events.md)
- [Architecture](architecture.md)
- [Notifications](../notifications/overview.md)
- [Tenancy](../../concepts/tenancy.md)
- [Event-driven architecture](../../concepts/event-driven-architecture.md)
- [Frontend architecture](../../concepts/frontend-architecture.md)
