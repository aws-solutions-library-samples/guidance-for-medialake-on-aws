---
type: Domain Overview
id: domain-notifications
title: Notifications
description: The Notifications service turns events from other services into a per-user inbox and a realtime push, and exposes the inbox, preferences and topic subscriptions through an HTTP API.
status: draft
owners:
- media-platform
resource_refs:
- stack:NotificationsStack
- stack:NotificationsApiServiceStack
sources:
- id: backend-src-notifications
  title: backend/src/notifications
  resource: ../../../backend/src/notifications
- id: notifications-models
  title: backend/src/notifications/models.py
  resource: ../../../backend/src/notifications/models.py
- id: notifications-delivery
  title: backend/src/notifications/delivery.py
  resource: ../../../backend/src/notifications/delivery.py
- id: notifications-dynamodb
  title: backend/src/notifications/utils/dynamodb.py
  resource: ../../../backend/src/notifications/utils/dynamodb.py
- id: notifications-config
  title: backend/src/notifications/config.py
  resource: ../../../backend/src/notifications/config.py
- id: notifications-stack
  title: infra/stacks/notifications_stack.py
  resource: ../../../infra/stacks/notifications_stack.py
- id: notifications-api-stack
  title: infra/stacks/notifications_api_service_stack.py
  resource: ../../../infra/stacks/notifications_api_service_stack.py
- id: buffered-subscription
  title: infra/constructs/data/buffered_subscription.py
  resource: ../../../infra/constructs/data/buffered_subscription.py
- id: route-permissions
  title: backend/src/auth/custom_authorizer/route_permissions.py
  resource: ../../../backend/src/auth/custom_authorizer/route_permissions.py
- id: system-permission-sets
  title: layers/shared-utilities/python/shared_utilities/system_permission_sets.py
  resource: ../../../layers/shared-utilities/python/shared_utilities/system_permission_sets.py
- id: deploy-config-models
  title: infra/config/models/yaml_models.py
  resource: ../../../infra/config/models/yaml_models.py
---

# Notifications

## Purpose

The Notifications service tells people about things that happened elsewhere in Media Lake. Other
services publish events; the service decides who needs to hear about each one, applies the
recipient's preferences, stores the notification in the recipient's inbox, and pushes a live
message to the browser when the recipient is connected. It also serves the inbox, the preferences
and the topic subscriptions over HTTP.

## Responsibilities

The service owns:

- the bridge functions that translate events from other services into notifications, and the
  queues that buffer the bridges' input, one per subscription;
- the single in-process delivery path that every notification takes: preference filter,
  idempotent store, realtime push;
- the per-user inbox: listing, read state, dismissal, counts and the summary of the notification
  center;
- the user's notification preferences and topic subscriptions;
- the routing table that decides, for each notification type, whether the inbox keeps it and
  whether a toast is allowed;
- the route that lets a tenant administrator write a notification into another member's inbox.

It does not own:

| Concern | Owner |
|---|---|
| The WebSocket connections and the delivery of realtime frames | [WebSocket transport](../websocket_transport/overview.md) |
| The facts that trigger a notification: pipeline, execution, review, comment, entity-view, download and storage events | The publishing services: [Pipelines](../pipelines/overview.md), [Reviews](../reviews/overview.md), [Entities](../entities/overview.md), [Assets](../assets/overview.md) |
| Tenant membership and team membership | [Tenants](../tenants/overview.md) and [Teams](../teams/overview.md) |
| Which roles hold which permissions | [Permissions](../permissions/overview.md) |
| Email and push delivery | No service. The preferences `emailEnabled` and `pushEnabled` are stored and returned, and no delivery code reads them. |

## Key concepts

| Term | Meaning |
|---|---|
| Notification | One message for one recipient, with a type, a title, a body, a priority, a severity and an optional link and actions. |
| Inbox | The notifications stored for one user in one tenant. The web application shows them in the notification center. |
| Bridge | A function that consumes events from one or more sources and delivers notifications for them. See [bridges](bridges.md). |
| Delivery | The in-process path `delivery.deliver` that filters, stores and pushes one notification for one recipient. See [delivery](delivery.md). |
| Source event | The event a notification is derived from. Its identity makes delivery idempotent. |
| Effect key | The deterministic notification identifier: a UUID derived from tenant, source event, recipient and type. |
| Claim | A second row stored with each notification. It records the notification identifier, so a replayed source event is recognised even after the notification is dismissed. |
| Notification type | One of the closed set in `NotificationType`; see [delivery](delivery.md#routing-by-type). |
| Priority | `low`, `normal` or `high`. `low` never allows a toast; `high` allows a toast for any type. |
| Severity | `critical`, `warning`, `success` or `info`. The producer sets it, or the service derives it from type and priority. |
| Toast | A transient pop-up in the browser. The service decides whether one is allowed; the browser shows it. |
| Preferences | Per-user switches: disabled types, realtime on or off, toast on or off, and toast-muted types. |
| Subscription | A user's opt-in to a topic. Only `pipeline.created`, `pipeline.deployed` and `pipeline.failed` exist. |
| Soft dismiss | A deployment mode in which dismissing keeps the row and marks it dismissed instead of deleting it. |

## Architecture

```mermaid
flowchart LR
    src[Pipelines, Reviews, Assets, Entities, Comments, Agents] -- events --> bus{{Event bus}}
    bus --> q[Buffered queue per bridge]
    q --> br[Bridge functions]
    br --> del[delivery.deliver]
    api[Notifications API] --> del
    api --> table[(notifications table)]
    del --> table
    del --> bus
    bus --> ws[WebSocket transport]
    ws --> browser[Browser]
    browser --> api
```

The diagram shows events entering through buffered queues, the bridges and the send route
converging on one delivery function, the inbox table, and the realtime message returning to the
browser through the WebSocket transport.

Two stacks deploy the service. `NotificationsStack` creates the table, the bridge functions
and one buffered subscription per event source. `NotificationsApiServiceStack` creates the API
function that serves the `/notifications` routes on the shared REST API. Both functions are
packaged from `backend/src/notifications`; the domain code ships inside each function package and
is not deployed as a Lambda layer. See [architecture](architecture.md).

## Data model

The service stores records in one DynamoDB table, `notifications`, with a partition key `PK`, a
sort key `SK` and one global secondary index, `TypeIndex`, on `GSI1PK` and `GSI1SK`. Every
per-user row lives in the partition `TENANT#{tenantId}#USER#{userId}`, so a user identifier alone
never addresses another tenant's data. The table has point-in-time recovery and uses the
time-to-live attribute `ttl`.

```mermaid
erDiagram
    USER_PARTITION ||--o{ NOTIFICATION : holds
    USER_PARTITION ||--o{ CLAIM : holds
    USER_PARTITION ||--o| PREFERENCES : holds
    USER_PARTITION ||--o{ SUBSCRIPTION : holds
    NOTIFICATION ||--|| CLAIM : "is shadowed by"
    NOTIFICATION {
        string partition_key PK "TENANT#{tenantId}#USER#{userId}"
        string sort_key "NOTIF#{timestamp}#{notificationId}"
        string notification_id
        string type
        string title
        string body
        string priority
        string severity
        boolean read
        boolean dismissed
        string timestamp
        number ttl
    }
    CLAIM {
        string partition_key PK "TENANT#{tenantId}#USER#{userId}"
        string sort_key "CLAIM#{notificationId}"
        string row_sk
        number ttl
    }
    PREFERENCES {
        string partition_key PK "TENANT#{tenantId}#USER#{userId}"
        string sort_key "PREF#notifications"
        list disabled_types
        boolean realtime_enabled
        boolean toast_enabled
        list toast_disabled_types
    }
    SUBSCRIPTION {
        string partition_key PK "TENANT#{tenantId}#USER#{userId}"
        string sort_key "SUB#{topic}"
        string gsi1_partition "TENANT#{tenantId}#TOPIC#{topic}"
        string gsi1_sort "USER#{userId}"
        string topic
        string created_at
    }
```

The diagram shows the four record kinds that share a user partition and the claim that shadows
each notification.

- A **notification** row has the sort key `NOTIF#{timestamp}#{notificationId}`. The timestamp is
  the source event's time, so the sort order is the order of the events. The row also carries
  `GSI1PK = TYPE#{type}` and `GSI1SK = TS#{timestamp}`; the service writes these attributes and
  no code queries `TypeIndex` by them.
- A **claim** row has the sort key `CLAIM#{notificationId}` and stores the notification's sort key
  in `row_sk`. A lookup by identifier reads the claim, then the row.
- A **preferences** row exists only after the user saves preferences. Without one, every switch
  is on and no type is disabled.
- A **subscription** row is indexed in `TypeIndex` by tenant and topic, so a bridge finds every
  subscriber of a topic with one query.
- The notification row expires after `NOTIFICATION_TTL_DAYS` days and the claim after
  `NOTIFICATION_CLAIM_TTL_DAYS` days. In the default mode dismissal deletes the
  notification row, and in soft mode it marks the row dismissed. In both modes the claim stays. Preferences and subscriptions do not expire.
- The notification identifier is the effect key described in [delivery](delivery.md#idempotency).
  Other services read none of these rows: they reach the inbox only through the API.

## Interfaces

| Interface | Reference |
|---|---|
| HTTP API, `/notifications` | [API](api.md) |
| Events consumed and published | [Events](events.md) |
| Inbox, preferences and subscriptions behaviour | [Inbox](inbox.md) |
| Bridge routing rules | [Bridges](bridges.md) |
| Error codes | The error tables in each topic page, and the shared catalog in `layers/shared-utilities/python/shared_utilities/exceptions.py` |
| Permissions | `backend/src/auth/custom_authorizer/route_permissions.py` |

The routes require these permissions:

| Routes | Permission |
|---|---|
| List, unread count, summary, read one, read all, dismiss one, dismiss all, get and update preferences | None at the edge. The caller acts on their own inbox, and the handler accepts only a user principal. |
| `GET /notifications/subscriptions` | `notifications:list` |
| `POST /notifications/subscriptions`, `DELETE /notifications/subscriptions/{topic}` | `notifications:update` |
| `POST /notifications/send` | `notifications:send` |

The Viewer and Editor roles hold `notifications:list` and `notifications:update`. Only a holder of
`*:*`, which is the tenant administrator, holds `notifications:send`.

## Configuration

The service has no block in the deployment configuration file. These runtime settings come from
environment variables set by the stacks:

| Key | Default | Meaning |
|---|---|---|
| `NOTIFICATIONS_TABLE_NAME` | none | The notifications table. |
| `NOTIFICATION_TTL_DAYS` | `10` | Days a notification row lives. |
| `NOTIFICATION_CLAIM_TTL_DAYS` | `30` | Days a claim row lives. |
| `NOTIFICATIONS_SOFT_DISMISS` | `false` | When `true`, dismissal marks the row instead of deleting it. `NotificationsApiServiceStack` sets this from its `soft_dismiss` property, which defaults to `false`. |
| `USERS_TABLE_NAME` | none | The users table. The send route reads one membership row from it. Set on the API function. |
| `EVENT_BUS_NAME` | none | The central event bus. Every bridge raises an error on its first invocation when it is empty. |
| `PLATFORM_API_BASE_URL` | none | The shared REST API endpoint. The comment-mention and collection-grants bridges use it to expand a team, and the integration-authorization bridge uses it to read the tenant's administrators. Without it, a team mention or grant yields no recipients, and the integration-authorization bridge fails every record until it is dead-lettered. |
| `UI_BASE_URL` | empty | A prefix for the interrupt link in approval notifications. The stack does not set it, so the link is the root-relative path `/interrupts/{interruptId}`. |

## Dependencies

| Calls | For |
|---|---|
| DynamoDB | The notifications table, and one strongly consistent read of the users table per send. |
| EventBridge | Consuming events through buffered queues, and publishing the realtime frame and the inbox events. |
| SQS | One main queue and one dead-letter queue per bridge subscription. |
| Teams API | Expanding a team into member identifiers for comment mentions and collection grants. The agent-execution bridge calls it for agent approvals only where `PLATFORM_API_BASE_URL` is set, which the stack does not do. Signed with the `NotificationsService` identity. |

| Called by | For |
|---|---|
| The web application | Every inbox, preferences and subscription route. |
| Tenant administrators, services and API keys holding `notifications:send` | The send route. |
| [WebSocket transport](../websocket_transport/overview.md) | Delivering the realtime frame the service publishes on `notifications:user:{userId}`. |
| [Audit](../audit/overview.md) | Recording the inbox events the service publishes. |

## Security and tenancy

- Every row key starts with the tenant. The key builder raises an error when the tenant or the
  user is missing, so no write or read can use an unscoped partition.
- Every inbox route takes the tenant and the user from the authenticated context. The handler
  rejects a principal that is not a user with `FORBIDDEN` (403). A notification is therefore
  visible only to its recipient.
- A notification identifier that belongs to another user or tenant is never found, because the
  lookup key is the caller's own partition.
- The send route takes the tenant from the token and never from the request. It requires the
  recipient to be an active member of that tenant and answers `NOT_FOUND` (404) for an unknown
  user, a user of another tenant and a suspended member alike.
- No event on the bus can create a notification directly. Delivery is an in-process call, so only
  the bridges and the send route write to inboxes.
- The realtime channel `notifications:user:{userId}` accepts a subscription only from the
  connection whose authenticated user matches the channel. See
  [WebSocket transport](../websocket_transport/overview.md).
- The table uses an AWS-managed encryption key. Queues are encrypted and accept TLS only.
- A notification link is an in-app path. The send route rejects any other form. Download and
  storage links carry no signed URL.
- The bridge functions share one execution role, except the comment-mention and collection-grants
  bridges, which share a second one because they expand teams. Each has read and write access to
  the notifications table and `events:PutEvents` on the central bus. The team-expanding role also
  holds `execute-api:Invoke` on `GET` `/teams/*`. The integration-authorization bridge runs on the
  shared role, which therefore also holds `execute-api:Invoke` on `GET` `/permissions/tenant-admins`;
  the authorizer limits what the `notifications-service` identity may call to `teams.members:list`
  and `permissions:list`.

## Limits

| Limit | Value | Reference |
|---|---|---|
| Notification row lifetime | 10 days by default | [Configuration](#configuration) |
| Claim lifetime | 30 days by default | [Configuration](#configuration) |
| Page size of the list route | 1 to 100, default 50 | [Inbox](inbox.md) |
| Query pages read for one list request | 50 | [Inbox](inbox.md) |
| Title length of a sent notification | 1 to 500 characters | [Delivery](delivery.md) |
| Body length of a sent notification | 1 to 5,000 characters | [Delivery](delivery.md) |
| Idempotency key length | 1 to 256 characters | [Delivery](delivery.md) |
| Action URL length | 2,048 characters | [Delivery](delivery.md) |
| Approver recipients per agent interrupt | 50 | [Bridges](bridges.md) |
| Mentioned recipients per review comment | 50 | [Bridges](bridges.md) |
| Records per bridge invocation | 10 | [Bridges](bridges.md) |
| Deliveries before a record is dead-lettered | 5 | [Bridges](bridges.md) |
| Bridge function timeout | 60 seconds | [Bridges](bridges.md) |

## Operations

- Each buffered subscription raises three alarms: the age of the oldest message in the
  dead-letter queue (`{prefix}-{environment}-{name}-dlq-depth`), an escalation alarm when a
  dead-lettered record reaches the failed-message store (`{prefix}-{environment}-{name}-dlq-escalated`),
  and the age of the oldest message in the main queue (`{prefix}-{environment}-{name}-backlog-age`,
  300 seconds over three one-minute periods). The queue names are listed in [bridges](bridges.md).
- The bridges publish metrics in the namespace `{prefix}/Notifications`. The delivery path counts
  `NotificationsPersisted`, `NotificationsDeduplicated`, `NotificationsFiltered`,
  `RealtimeNotificationsPublished`, `RealtimeNotificationsSkipped` and `RealtimeNotificationErrors`.
  The shared bridge code counts `BridgeRecordsRefused` and `BridgeRecordsRetried`.
  Each bridge counts its processed events: `PipelineEventsBridged`, `AgentExecutionEventsBridged`,
  `AgentInterruptsBridged`, `DownloadEventsBridged`, `StorageEventsBridged`, `ReviewEventsBridged`,
  `EntityViewEventsBridged`, `CommentMentionsBridged` and `CollectionGrantsBridged`. The bridges also count
  `BridgePublishErrors`, `AgentInterruptMemberLookupErrors` and `AgentInterruptNotifyTruncated`.
  Each API route counts its calls under a metric named for the operation, such as
  `ListNotifications`, `MarkAsRead`, `DismissNotification`, `DismissAllNotifications`,
  `SendNotification`, `GetPreferences` and `CreateSubscription`.
- A record that keeps failing moves to the subscription's dead-letter queue with its original
  envelope and can be replayed to the main queue. Replay is safe because delivery is idempotent.

## Related

- [Bridges](bridges.md)
- [Delivery](delivery.md)
- [Inbox](inbox.md)
- [Events](events.md)
- [Architecture](architecture.md)
- [API](api.md)
- [WebSocket transport](../websocket_transport/overview.md)
- [Event-driven architecture](../../concepts/event-driven-architecture.md)
- [Tenancy](../../concepts/tenancy.md)
