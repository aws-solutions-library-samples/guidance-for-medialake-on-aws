---
type: Domain Reference
title: Dashboard events
description: The events the Dashboard service publishes, the realtime notification it sends to a user's other devices, and how both are delivered.
status: draft
owners:
- media-platform
sources:
- id: dashboard-events
  title: backend/src/dashboard/domain/events.py
  resource: ../../../backend/src/dashboard/domain/events.py
- id: dashboard-realtime
  title: backend/src/dashboard/domain/realtime.py
  resource: ../../../backend/src/dashboard/domain/realtime.py
- id: dashboard-routes
  title: backend/src/dashboard/api/routes/dashboards.py
  resource: ../../../backend/src/dashboard/api/routes/dashboards.py
- id: dashboard-governance-routes
  title: backend/src/dashboard/api/routes/governance.py
  resource: ../../../backend/src/dashboard/api/routes/governance.py
- id: dashboard-websocket-authz
  title: backend/src/websocket_transport/authz/dashboard.py
  resource: ../../../backend/src/websocket_transport/authz/dashboard.py
- id: dashboard-constants
  title: infra/constants/_services/dashboard.py
  resource: ../../../infra/constants/_services/dashboard.py
- id: consumers
  title: contracts/consumers.json
  resource: ../../../contracts/consumers.json
---

# Dashboard events

## Overview

The Dashboard service publishes eight domain events with source `media-lake.dashboard`, and one
realtime notification. It consumes no events. No event of this service has a schema in
`contracts/events/`, so the event classes in `backend/src/dashboard/domain/events.py` define the
payloads, and no other service registers as a consumer in `contracts/consumers.json`.

## Delivery

- Each route publishes its events after the write succeeds. The service has no outbox, so an
  event is lost when the event bus is unconfigured or refuses it, and the route still succeeds.
- Every event carries the platform envelope: `event_id`, `timestamp`, `tenant_id` of the caller,
  and the `correlation_id` and `performed_by` of the request when present.
- `PlatformDefaultUpdated` declares no event group, because it is platform-wide and rare.
  Consumers compare its `version`.

## Emitted events

| Event | Published when | Payload fields |
|---|---|---|
| `DashboardCreated` | A personal dashboard is created. | `dashboard_id`, `tenant_id`, `name`, `widget_count`, `copied_from` |
| `DashboardDeleted` | A personal dashboard is deleted. | `dashboard_id`, `tenant_id` |
| `DashboardLayoutUpdated` | A personal dashboard is saved, reset, or set as default. | `dashboard_id`, `tenant_id`, `widget_count`, `action` |
| `WidgetAdded` | A save introduces a widget identifier. | `dashboard_id`, `tenant_id`, `widget_id`, `widget_type` |
| `WidgetRemoved` | A save drops a widget identifier. | `dashboard_id`, `tenant_id`, `widget_id`, `widget_type` |
| `TenantStandardUpdated` | The tenant standard is created or updated. | `tenant_id`, `version`, `allow_user_customization` |
| `TenantStandardRemoved` | The tenant standard is deleted. | `tenant_id`, `last_version` |
| `PlatformDefaultUpdated` | The platform default is updated. | `version`, `allow_tenant_standard`, `allow_user_customization` |

`action` of `DashboardLayoutUpdated` is `save`, `reset` or `set-default`. `copied_from` is the
`copyFrom` value of the request, or an empty string. Widget events compare widget identifiers
between the stored and the saved dashboard; a widget that keeps its identifier produces no event.
Widget definition writes publish no event.

## Realtime notification

A save, a reset and a set-default publish a `RealtimePublishRequested` envelope, through
`publish_realtime`, to the channel `dashboard:user:{userId}` of the acting user. The envelope has
the message type `DashboardLayoutUpdated` and the payload `type`, `dashboard_id` and `action`.
The [WebSocket transport](../websocket_transport/overview.md) delivers it to the connections
subscribed to that channel, so the user's other devices reload the dashboard.

- The notification is best-effort. The publisher skips it when the tenant, user or dashboard
  identifier is empty, and a publish failure is logged and never fails the write.
- The transport accepts a subscription to a `dashboard:user:{userId}` channel only from a
  connection whose authenticated user is `{userId}`, and only for the `user` scope.
- The payload reaches the subscriber unchanged. It holds no dashboard content.

A create, a delete and a widget change publish no realtime notification.

## Related

- [Overview](overview.md)
- [Architecture](architecture.md)
- [Personal dashboards](personal-dashboards.md)
