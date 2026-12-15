---
type: Domain Topic
title: Notifications delivery
description: How one notification is filtered by preferences, stored exactly once, routed to channels and pushed in realtime, and how an administrator sends one to another member.
status: draft
owners:
- media-platform
sources:
- id: delivery
  title: backend/src/notifications/delivery.py
  resource: ../../../backend/src/notifications/delivery.py
- id: channel-router
  title: backend/src/notifications/utils/channel_router.py
  resource: ../../../backend/src/notifications/utils/channel_router.py
- id: models
  title: backend/src/notifications/models.py
  resource: ../../../backend/src/notifications/models.py
- id: dynamodb
  title: backend/src/notifications/utils/dynamodb.py
  resource: ../../../backend/src/notifications/utils/dynamodb.py
- id: send-route
  title: backend/src/notifications/api/routes/send_notification.py
  resource: ../../../backend/src/notifications/api/routes/send_notification.py
- id: api-models
  title: backend/src/notifications/api/models.py
  resource: ../../../backend/src/notifications/api/models.py
- id: shared-events
  title: layers/shared-utilities/python/shared_utilities/events.py
  resource: ../../../layers/shared-utilities/python/shared_utilities/events.py
- id: membership
  title: layers/shared-utilities/python/shared_utilities/membership.py
  resource: ../../../layers/shared-utilities/python/shared_utilities/membership.py
---

# Notifications delivery

## Overview

`delivery.deliver` is the one path a notification takes into an inbox. The bridges call it once per
recipient, and `POST /notifications/send` calls it for the addressed member. The function reads the
recipient's preferences, stores the notification at most once, decides which channels apply, and
pushes a realtime message. Persistence failures propagate to the caller so that a buffered
consumer retries the source record.

## Rules and behaviour

### Delivery order

```mermaid
sequenceDiagram
    participant C as Bridge or send route
    participant D as delivery.deliver
    participant P as Preferences row
    participant N as Notifications table
    participant R as publish_realtime
    C->>D: NotificationRequest
    D->>P: get preferences
    alt type disabled by the user
        D-->>C: filtered
    else type enabled
        D->>N: create notification and claim
        alt claim already exists
            D-->>C: duplicate, no push
        else created, or type is not stored
            D->>R: frame on notifications:user:{userId}
            D-->>C: delivered
        end
    end
```

The diagram shows one request: the preference check comes first, the store second, and the
realtime push last and only after a new store.

1. The function reads the recipient's preferences. Without a preferences row, every type is
   enabled.
2. When the user disabled the notification type, the outcome is `filtered`. Nothing is stored or
   pushed, and the function counts `NotificationsFiltered`.
3. When the type is stored (see [Routing by type](#routing-by-type)), the function creates the
   notification. When the notification already exists, the outcome is `duplicate`: nothing is
   pushed, so a replay never shows a second toast. The function counts `NotificationsDeduplicated`
   or `NotificationsPersisted`.
4. The function computes the channels, and pushes a realtime message when the set contains
   `realtime` and the user's `realtime_enabled` is true.
5. The outcome is `delivered`.

A realtime failure after a successful store is logged and counted as `RealtimeNotificationErrors`.
It does not fail the delivery, because the stored notification is the record and the browser reads
the inbox. When no event bus is configured, the push is skipped and counted as
`RealtimeNotificationsSkipped`.

### Routing by type

The routing table in `utils/channel_router.py` fixes, for each type, whether a toast is allowed,
whether the notification center lists it, and whether the service stores it.

| Type | Toast | Notification center | Stored |
|---|---|---|---|
| `job_started` | No | No | No |
| `job_progress` | No | No | No |
| `job_completed` | Yes | Yes | Yes |
| `job_failed` | Yes | Yes | Yes |
| `comment_added` | No | Yes | Yes |
| `comment_mention` | Yes | Yes | Yes |
| `approval_requested` | Yes | Yes | Yes |
| `approval_granted` | Yes | Yes | Yes |
| `approval_rejected` | Yes | Yes | Yes |
| `asset_shared` | No | Yes | Yes |
| `system_announcement` | Yes | Yes | Yes |
| `entity_view_superseded` | No | Yes | Yes |
| `download_restore_started` | No | Yes | Yes |
| `collection_granted` | No | Yes | Yes |
| `integration_authorization_lost` | Yes | Yes | Yes |

The channel set of a notification combines the table, the priority and the preferences:

- `toast` is added when the user's `toast_enabled` is true, the type is not in
  `toast_disabled_types`, and either the priority is `high`, or the priority is `normal` and the
  table allows a toast. A `low` priority never adds `toast`.
- `notification_center` is added when the table lists the type in the center, for every priority.
- `realtime` is added when the user's `realtime_enabled` is true.

The channel set travels inside the realtime message. The browser decides what to display from it.
A type that the service does not store still produces a realtime message, which is why
`job_started` and `job_progress` notifications reach only connected browsers.

### Severity

A producer may set the severity. Otherwise the service derives it from the type, and a `high`
priority raises `info` and `success` to `critical`.

| Severity | Types |
|---|---|
| `critical` | `job_failed`, `approval_rejected` |
| `warning` | `approval_requested`, `entity_view_superseded`, `integration_authorization_lost` |
| `success` | `job_completed`, `approval_granted` |
| `info` | `comment_mention`, `comment_added`, `asset_shared`, `system_announcement`, `job_started`, `download_restore_started`, `collection_granted`, `job_progress` |

### Idempotency

The notification identifier is the effect key: a version 5 UUID over the tenant, the source event
identity, the recipient and the type, joined with the unit-separator character, in a fixed
namespace. The recipient is part of the key because one source event notifies many people. The
function raises `ValueError` when the tenant, the source event or the recipient is empty.

`NotificationRepository.create` writes the notification row and its claim row in one
`TransactWriteItems` call. Both writes require that the key does not exist. A cancellation caused
by a failed condition means the effect already exists, and the function returns `False`. Any other
cancellation raises.

The claim outlives the row by design. The row lives `NOTIFICATION_TTL_DAYS` days (10 by default) and
the claim `NOTIFICATION_CLAIM_TTL_DAYS` days (30 by default), long enough to cover the queue
retention, the dead-letter retention and a replay. A dismissal deletes only the row, so a late
redrive within the claim's lifetime does not bring a dismissed notification back.

### Realtime push

The push uses `publish_realtime` with the source `media-lake.notifications`, the tenant of the
recipient, the channel `notifications:user:{userId}` and the message type `notification`. The
payload holds the notification, without its null fields, and the channel set. The
[WebSocket transport](../websocket_transport/overview.md) delivers it to the connections of that
user.

### Sending to a member

`POST /notifications/send` writes a notification into another member's inbox. It has one contract
for every principal type.

- The route requires `notifications:send`. The edge enforces it, and the handler checks it again.
  Tenant administrators hold it through `*:*`. `notifications:update`, which every role holds for
  its own inbox, does not imply it.
- The tenant is the caller's own and comes from the token. The request has no `tenantId`, and any
  unknown field is rejected.
- The recipient must be an active member of the caller's tenant, checked with one strongly
  consistent read of the membership row in the users table. An unknown user, a member of another
  tenant and a suspended member all produce the same `NOT_FOUND` (404), so the route cannot be used
  to discover user identifiers of other tenants.
- The caller's `idempotencyKey` becomes the source event identity. A second send with the same key,
  recipient and type returns `duplicate: true` and shows no second toast.
- The notification time is `occurredAt` when the caller supplies it, and the current time
  otherwise.

| Request field | Required | Rule |
|---|---|---|
| `recipientUserId` | Yes | At least one character. |
| `notificationType` | Yes | One of the types in the routing table. |
| `idempotencyKey` | Yes | 1 to 256 characters. |
| `title` | Yes | 1 to 500 characters. |
| `body` | Yes | 1 to 5,000 characters. |
| `priority` | No | `low`, `normal` or `high`; default `normal`. |
| `occurredAt` | No | The visible time of the notification. |
| `actionUrl` | No | An in-app path, at most 2,048 characters. |
| `metadata` | No | An object. |
| `groupKey` | No | A grouping key. |

An `actionUrl` is accepted only when it starts with `/`, does not start with `//`, contains no
backslash, has no `:` in the part before any `?` or `#`, and contains no control character. A
scheme, a protocol-relative host and the `/\host` form are therefore refused.

The response is `{notificationId, delivered: true, duplicate}` after a delivery, and
`{delivered: false, reason: "disabled_by_user"}` when the recipient disabled the type. For a type
that the service does not store, the response still carries a `notificationId` and
`duplicate: false`, because there is no stored row to detect.

## Interfaces

- API: `POST /notifications/send`; see [API](api.md).
- Records: the notification, claim and preferences rows described in [overview](overview.md#data-model).
- Events: the `RealtimePublishRequested` frame the push publishes; see [events](events.md).
- Callers: the [bridges](bridges.md) and the send route.

## Errors

| Code or status | Condition |
|---|---|
| `FORBIDDEN` (403) | The caller lacks `notifications:send`, or the token has no tenant. |
| `BAD_REQUEST` (400) | The body has an unknown field, a missing field, a value outside its length limits, an unknown notification type or priority, or an `actionUrl` that is not an in-app path. |
| `NOT_FOUND` (404) | The recipient is not an active member of the caller's tenant. |
| Exception from the store | A DynamoDB failure other than a failed condition propagates. A bridge retries the source record. The send route answers with a server error. |

## Limits

| Limit | Value |
|---|---|
| Notification row lifetime | `NOTIFICATION_TTL_DAYS`, default 10 days |
| Claim lifetime | `NOTIFICATION_CLAIM_TTL_DAYS`, default 30 days |
| Tenant and recipient identifiers | 1 to 256 characters, no `#` and no whitespace |
| Send request sizes | See the field table above |

## Related

- [Bridges](bridges.md)
- [Inbox](inbox.md)
- [Events](events.md)
- [Overview](overview.md)
- [WebSocket transport](../websocket_transport/overview.md)
- [Tenancy](../../concepts/tenancy.md)
