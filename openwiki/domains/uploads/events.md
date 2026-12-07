---
type: Domain Reference
title: Uploads events
description: The event the Uploads service publishes, the event it consumes to link an asset to an upload session, and how both are delivered.
status: draft
owners:
- media-platform
sources:
- id: uploads-events
  title: backend/src/uploads/events.py
  resource: ../../../backend/src/uploads/events.py
- id: uploads-worker
  title: backend/src/uploads/workers/asset_registered/handler.py
  resource: ../../../backend/src/uploads/workers/asset_registered/handler.py
- id: uploads-stack
  title: infra/stacks/uploads_service_stack.py
  resource: ../../../infra/stacks/uploads_service_stack.py
- id: assets-events
  title: backend/src/assets/domain/events.py
  resource: ../../../backend/src/assets/domain/events.py
- id: shared-events
  title: layers/shared-utilities/python/shared_utilities/events.py
  resource: ../../../layers/shared-utilities/python/shared_utilities/events.py
- id: consumers
  title: contracts/consumers.json
  resource: ../../../contracts/consumers.json
---

# Uploads events

## Overview

The Uploads service publishes `UploadRegistered`, with source `media-lake.uploads`. It
consumes `AssetCreated` from `media-lake.assets`, which tells it that an object it
presigned has become an asset. Neither event has a schema in `contracts/events/`, and
`contracts/consumers.json` registers no Uploads consumer. The classes in
`backend/src/uploads/events.py` and `backend/src/assets/domain/events.py` define the payloads.

## Delivery

- **Subscription.** An EventBridge rule on the central event bus matches source `media-lake.assets` and
  detail type `AssetCreated`, and targets the SQS queue `uploads-asset-registered`.
- **Queue.** The queue holds a message for 4 days, hides a received message for 330 seconds, and
  moves it to its dead-letter queue after 3 receives.
- **Worker.** The `asset_registered` worker reads batches of up to 10 messages and reports failed
  items individually, so one bad record does not retry the batch.
- **Delivery guarantee.** SQS and EventBridge deliver at least once. The worker is idempotent: only the
  first delivery that finds no `notifiedAt` attribute on the session emits `UploadRegistered`.
- **Publishing.** The worker publishes through the shared `publish_event` helper, which adds the
  event envelope and returns nothing when the bus is not configured or the send fails. The worker's
  role holds `events:PutEvents` on the central bus.

## Emitted events

| Event | Published when | Contract |
|---|---|---|
| `UploadRegistered` | The worker links an upload session to the asset that came from it. | — |

`UploadRegistered` carries these fields in addition to the shared envelope:

| Field | Meaning |
|---|---|
| `upload_id` | The upload session identifier. |
| `tenant_id` | The tenant of the session. |
| `user_id` | The user who started the upload. |
| `asset_id` | The asset the object became. |
| `file_name` | The declared file name. |
| `context` | The upload context of the session. |

The event is emitted once per session. No service in this repository subscribes to it; the
upload tray reads the same fact from the session's `assetId` and `registrationStatus`.

## Consumed events

| Event | Source | Handled by |
|---|---|---|
| `AssetCreated` | `media-lake.assets` | The `asset_registered` worker. |

The assets domain describes `AssetCreated` in [events](../assets/events.md). The worker uses these
fields of its detail: `upload_session_id`, `tenant_id` and `asset_id`. The Assets service fills
`upload_session_id` from the `medialake-upload-session` object tag of the registered object, and it is
empty for assets that did not come from an upload.

The worker handles each event as follows:

1. An event without `upload_session_id` is ignored. An event with a session identifier but without
   `tenant_id` or `asset_id` is logged and ignored.
2. The session is read by tenant and identifier. A missing session, because it has expired or the tag
   is foreign, is a no-op.
3. The session gets `assetId`, `registrationStatus` set to `registered` and `updatedAt`. When the
   session's `metadata` holds `collections`, or a single `collectionId`, the worker also stores a
   `pendingActions` list with one `collection-add` entry per collection. The service applies none of those
   entries.
4. The update is conditional on the session having no `notifiedAt`. A failed condition means a
   duplicate delivery, which the worker acknowledges.
5. The worker publishes `UploadRegistered` and, when the bus accepts it, sets `notifiedAt`. The
   `UploadsCorrelated` metric counts the session.

A publish that fails does not fail the message, so the worker acknowledges it and does not retry the
emission itself. A later duplicate delivery finds no `notifiedAt` and publishes again.

Both registrants lead to the event. For managed uploads, Uploads passes the object tags to the Assets
service itself. For connector and alias uploads, the S3 connector worker reads the object's tags and
passes them in its registration request, so the `AssetCreated` event it causes carries the session
identifier.

## Related

- [Overview](overview.md)
- [Sessions](sessions.md)
- [Architecture](architecture.md)
- [Assets events](../assets/events.md)
- [Event-driven architecture](../../concepts/event-driven-architecture.md)
