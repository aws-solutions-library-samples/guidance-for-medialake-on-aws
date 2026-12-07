---
type: Domain Topic
title: Notifications inbox
description: How a user lists, counts, reads and dismisses notifications, and how preferences and topic subscriptions behave.
status: draft
owners:
- media-platform
sources:
- id: api-handler
  title: backend/src/notifications/api/handler.py
  resource: ../../../backend/src/notifications/api/handler.py
- id: list-route
  title: backend/src/notifications/api/routes/list_notifications.py
  resource: ../../../backend/src/notifications/api/routes/list_notifications.py
- id: unread-route
  title: backend/src/notifications/api/routes/unread_count.py
  resource: ../../../backend/src/notifications/api/routes/unread_count.py
- id: mark-read-route
  title: backend/src/notifications/api/routes/mark_read.py
  resource: ../../../backend/src/notifications/api/routes/mark_read.py
- id: dismiss-route
  title: backend/src/notifications/api/routes/dismiss_notification.py
  resource: ../../../backend/src/notifications/api/routes/dismiss_notification.py
- id: preferences-route
  title: backend/src/notifications/api/routes/manage_preferences.py
  resource: ../../../backend/src/notifications/api/routes/manage_preferences.py
- id: subscriptions-route
  title: backend/src/notifications/api/routes/manage_subscriptions.py
  resource: ../../../backend/src/notifications/api/routes/manage_subscriptions.py
- id: api-request-models
  title: backend/src/notifications/api/models.py
  resource: ../../../backend/src/notifications/api/models.py
- id: dynamodb
  title: backend/src/notifications/utils/dynamodb.py
  resource: ../../../backend/src/notifications/utils/dynamodb.py
- id: models
  title: backend/src/notifications/models.py
  resource: ../../../backend/src/notifications/models.py
- id: route-permissions
  title: backend/src/auth/custom_authorizer/route_permissions.py
  resource: ../../../backend/src/auth/custom_authorizer/route_permissions.py
- id: events-domain
  title: backend/src/notifications/domain/events.py
  resource: ../../../backend/src/notifications/domain/events.py
---

# Notifications inbox

## Overview

The inbox is the set of notifications stored for one user in one tenant. The API lists them,
counts them, marks them read, dismisses them and stores the user's preferences and topic
subscriptions. Every route works on the caller's own partition, `TENANT#{tenantId}#USER#{userId}`,
so a route cannot reach another user's data.

## Rules and behaviour

### Access

The routes for the inbox and for preferences call `require_end_user`, which rejects a principal
whose type is not `user` with `FORBIDDEN` (403). The edge requires no permission for them. The
subscription routes do not call this check and rely on the permissions `notifications:list` and
`notifications:update`.

### Listing

`GET /notifications` returns the user's notifications, newest first.

- `pageSize` is between 1 and 100 and defaults to 50.
- `read` filters by read state. The value `true` selects read notifications and any other value
  selects unread ones. `type` filters by notification type with an exact match and is not validated
  against the type list.
- DynamoDB applies its `Limit` before the filter, so one query can return fewer matches than the
  page needs. The repository therefore reads up to 50 query pages per request until it has a full
  page, and asks each query only for the rows still missing.
- The `nextCursor` is the key of the last returned item, so every visible row is returned exactly
  once across pages. When the 50-page bound ends a request with a short page, the cursor is the
  query's resume key. `hasMore` is true exactly when a cursor exists. The cursor is opaque.
- Soft-dismissed rows are excluded. A row that fails model validation, such as a type that this
  version does not know, is skipped and logged with its keys; it does not fail the page.

### Counts

- `GET /notifications/unread-count` returns `{count}`: the unread, non-dismissed rows. The
  repository sums `Count` across every query page until no continuation key remains.
- `GET /notifications/summary` returns `total`, `unread`, `bySeverity` and `bySeverityUnread` for
  the non-dismissed rows. Each severity map has the keys `critical`, `warning`, `success` and
  `info`. A row without a stored severity takes the severity derived from its type and priority; a
  severity value outside the four counts as `info`.

### Read state

- `PATCH /notifications/{notificationId}/read` finds the row through its claim, then updates it
  with a condition that the row still exists, so a row deleted in between is not recreated. Marking
  an already-read notification is a success. An unknown identifier, another user's or another
  tenant's notification, and a dismissed notification answer `NOT_FOUND` (404). The route then
  publishes `NotificationRead`.
- `PATCH /notifications/read-all` collects the keys of every unread row across all pages, then
  updates each with the same existence condition. The filter does not exclude soft-dismissed rows.
  The route returns `{success: true}` and publishes `AllNotificationsRead`.

### Dismissal

- `DELETE /notifications/{notificationId}` dismisses one notification and answers 204. It answers
  `NOT_FOUND` (404) in the same cases as the read route. The route then publishes
  `NotificationDismissed`.
- In the default mode the row is deleted. When `NOTIFICATIONS_SOFT_DISMISS` is `true`, the row
  keeps its data and gains `dismissed: true` and `dismissed_at`. Both operations carry a condition
  on the row's existence, and the soft form also requires that the row is not yet dismissed, so
  two racing dismissals report one success. List, count and summary queries exclude dismissed rows.
  The claim is never deleted.
- `DELETE /notifications` clears every notification and answers `{success: true, dismissed: n}`.
  It skips rows that are already soft-dismissed, applies the mode of the single dismissal to each
  row and publishes `AllNotificationsDismissed`.
- `DELETE /notifications?through={timestamp}` clears only notifications at or before the timestamp.
  The value must be an ISO-8601 timestamp, otherwise the route answers `BAD_REQUEST` (400). The
  bound is a range on the sort key `NOTIF#{timestamp}#{id}`, so it compares the text of the
  timestamp with the stored event times. A client that offers undo sends the newest timestamp it
  displayed, so notifications that arrive in the undo window survive.

### Preferences

- `GET /notifications/preferences` returns the stored preferences, or the defaults when the user
  has none: no disabled type, `realtimeEnabled`, `toastEnabled`, `emailEnabled` and `pushEnabled`
  all `true`, and no toast-muted type.
- `PATCH /notifications/preferences` applies the fields present in the body on top of the stored
  preferences and returns the result. Both routes return the stored model, which includes `tenantId` and `userId`. The fields are `disabledTypes`, `realtimeEnabled`,
  `toastEnabled`, `toastDisabledTypes`, `emailEnabled` and `pushEnabled`. An unknown field is
  rejected. The route publishes `NotificationPreferencesUpdated`.
- `disabledTypes` stops delivery of those types entirely. `toastEnabled` and `toastDisabledTypes`
  stop only the toast. `realtimeEnabled` stops the realtime push and leaves storage unchanged.
  `emailEnabled` and `pushEnabled` are stored and returned, and no code acts on them.

### Subscriptions

A subscription opts a user into a topic. The topics are `pipeline.created`, `pipeline.deployed` and
`pipeline.failed`, and only the pipeline bridge reads them.

- `GET /notifications/subscriptions` returns `{items}` with every subscription of the caller.
- `POST /notifications/subscriptions` with `{topic}` creates a subscription and answers 201. A
  repeated request leaves the original `createdAt` unchanged and also answers 201.
- `DELETE /notifications/subscriptions/{topic}` removes the subscription and answers
  `{topic, unsubscribed: true}`. It answers `NOT_FOUND` (404) when the caller was not subscribed,
  and `BAD_REQUEST` (400) with the code `NOTIF_SUBSCRIPTION_INVALID_TOPIC` in its message when the
  topic is unknown.

## States and transitions

```mermaid
stateDiagram-v2
    [*] --> unread : stored
    unread --> read : mark read
    read --> read : mark read again
    unread --> dismissed : dismiss (soft mode)
    read --> dismissed : dismiss (soft mode)
    unread --> removed : dismiss (default mode)
    read --> removed : dismiss (default mode)
    unread --> [*] : row expires
    read --> [*] : row expires
    dismissed --> [*] : row expires
    removed --> [*]
```

The diagram shows the states of a stored notification. In soft mode the dismissed row stays until
its lifetime ends, and in the default mode the row is removed at once. In both modes the claim
remains until its own lifetime ends.

| Command | From | To |
|---|---|---|
| `PATCH /notifications/{notificationId}/read`, `PATCH /notifications/read-all` | `unread` | `read` |
| `DELETE /notifications/{notificationId}`, `DELETE /notifications` in soft mode | `unread`, `read` | `dismissed` |
| `DELETE /notifications/{notificationId}`, `DELETE /notifications` in the default mode | `unread`, `read` | `removed` |

## Interfaces

| Route | Repository operation |
|---|---|
| `GET /notifications` | `list_notifications` |
| `GET /notifications/unread-count` | `get_unread_count` |
| `GET /notifications/summary` | `get_summary` |
| `PATCH /notifications/{notificationId}/read` | `mark_as_read` |
| `PATCH /notifications/read-all` | `mark_all_as_read` |
| `DELETE /notifications/{notificationId}` | `dismiss` |
| `DELETE /notifications` | `dismiss_all` |
| `GET` and `PATCH /notifications/preferences` | `get_preferences`, `save_preferences` |
| `GET` and `POST` `/notifications/subscriptions`, `DELETE` `/notifications/subscriptions/{topic}` | `list_for_user`, `subscribe`, `unsubscribe` |

The full route reference is in [API](api.md). The events the routes publish are in
[events](events.md).

## Errors

| Code | Status | Condition |
|---|---|---|
| `FORBIDDEN` | 403 | The principal is not a user, on an inbox or preferences route. |
| `NOT_FOUND` | 404 | The notification does not exist for the caller or is dismissed; or the caller is not subscribed to the topic. |
| `INTERNAL_ERROR` | 500 | The `cursor` query parameter is not base64-encoded JSON. The decoding has no guard. |
| `BAD_REQUEST` | 400 | `through` is not an ISO-8601 timestamp; a body has an unknown field or an unknown type or topic; the topic path segment is unknown. |

## Limits

| Limit | Value |
|---|---|
| Page size | 1 to 100, default 50 |
| Query pages read for one list request | 50 |
| Notification row lifetime | `NOTIFICATION_TTL_DAYS`, default 10 days |

## Related

- [Delivery](delivery.md)
- [Bridges](bridges.md)
- [API](api.md)
- [Overview](overview.md)
