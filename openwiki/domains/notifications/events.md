---
type: Domain Reference
title: Notifications events
description: The events the Notifications service consumes and publishes, and how the service receives them.
status: draft
owners:
- media-platform
sources:
- id: notifications-events
  title: backend/src/notifications/domain/events.py
  resource: ../../../backend/src/notifications/domain/events.py
- id: notifications-delivery
  title: backend/src/notifications/delivery.py
  resource: ../../../backend/src/notifications/delivery.py
- id: notifications-bridge-common
  title: backend/src/notifications/bridge_common.py
  resource: ../../../backend/src/notifications/bridge_common.py
- id: notifications-stack
  title: infra/stacks/notifications_stack.py
  resource: ../../../infra/stacks/notifications_stack.py
- id: buffered-subscription
  title: infra/constructs/data/buffered_subscription.py
  resource: ../../../infra/constructs/data/buffered_subscription.py
- id: consumers
  title: contracts/consumers.json
  resource: ../../../contracts/consumers.json
- id: shared-events
  title: layers/shared-utilities/python/shared_utilities/events.py
  resource: ../../../layers/shared-utilities/python/shared_utilities/events.py
---

# Notifications events

## Overview

The service consumes events from the sources listed below and publishes two kinds of events: inbox events from
the API routes, and one realtime frame per delivered notification. The service publishes with the
source `media-lake.notifications`. No event on the bus asks the service to create a notification;
only the bridges and `POST /notifications/send` do. Where an event has a schema, the schema in
`contracts/events/` is the contract and its page under `openwiki/contracts/` documents it.

## Delivery

- **Consumption is buffered.** Each bridge subscription sends matching events to its own SQS queue.
  The bridge function reads the queue with partial-batch reporting, so a failed record retries
  alone. After five deliveries a record moves to the subscription's dead-letter queue with its
  original envelope. A transport failure of the rule target lands in the same dead-letter queue.
  See [bridges](bridges.md).
- **Consumption is idempotent.** The notification identifier derives from the source event, the
  recipient and the type, so a redelivered or replayed event changes nothing. See
  [delivery](delivery.md#idempotency).
- **Publication is fire and forget.** The routes publish an inbox event after the repository call
  succeeds. A publish failure does not fail the route. The inbox events do not use an outbox.

## Published events

| Event | Published when | Detail | Contract |
|---|---|---|---|
| `NotificationRead` | `PATCH /notifications/{notificationId}/read` succeeds. | `notification_id`, `user_id` | — |
| `AllNotificationsRead` | `PATCH /notifications/read-all` completes. | `user_id` | — |
| `NotificationDismissed` | `DELETE /notifications/{notificationId}` succeeds. | `notification_id`, `user_id` | — |
| `AllNotificationsDismissed` | `DELETE /notifications` completes. | `user_id` | — |
| `NotificationPreferencesUpdated` | `PATCH /notifications/preferences` saves. | `user_id` | — |
| `TenantDataErased` | The tenant erasure worker has deleted a deleted tenant's notification rows. Detail: `tenant_id`, `domain` (`notifications`), `items_deleted`, `erasure_contract_version`. | `tenant-data-erased` |
| `RealtimePublishRequested` | A delivery reaches the push step. | Channel `notifications:user:{userId}`, message type `notification`, and a payload with `type`, `notification` and `channels`. | The WebSocket transport defines the envelope; see [WebSocket transport events](../websocket_transport/events.md). |

The service publishes no event when a notification is queued. The unused `NotificationCreated` class
was deleted.

The Audit service indexes the events of the source `media-lake.notifications`; see
[Audit](../audit/overview.md).

## Consumed events

| Event | Source | Handled by | Effect |
|---|---|---|---|
| `PipelineCreated`, `PipelineDeployed`, `PipelineDeploymentFailed` | `media-lake.pipelines` | Pipeline bridge | Notifies the creator and the subscribers of the matching topic. |
| `TriggerRejected` | `media-lake.pipelines` | Pipeline bridge | Notifies the pipeline owner and the `pipeline.failed` subscribers when an automated start was refused. Schema: `contracts/events/trigger-rejected.schema.json`. |
| `ExecutionCompleted`, `ExecutionFailed` | `media-lake.pipelines` | Agent-execution bridge | Notifies the user who launched the run. |
| `AgentInterruptOpened` | `media-lake.agents` | Agent-execution bridge | Notifies the approvers of a paused run. Schema: `contracts/events/agent-interrupt-opened.schema.json`; `contracts/consumers.json` registers this consumption. |
| `DownloadRestoreStarted`, `DownloadReady`, `DownloadFailed` | `media-lake.assets` | Downloads bridge | Notifies the owner of the download job. |
| `ArchiveRetrievalCompleted` | `media-lake.assets` | Downloads bridge | Notifies the requester. Contract: `openwiki/contracts/archive-retrieval-completed.md`. |
| `StorageTierChanged` | `media-lake.assets` | Downloads bridge | Notifies the requester. Contract: `openwiki/contracts/storage-tier-changed.md`. |
| `StorageTierRequestFailed` | `media-lake.assets` | Downloads bridge | Notifies the requester. Contract: `openwiki/contracts/storage-tier-request-failed.md`. |
| `StorageTierBulkCompleted` | `media-lake.assets` | Downloads bridge | Notifies the requester with the counts of a bulk placement. Contract: `openwiki/contracts/storage-tier-bulk-completed.md`. |
| `ReviewAssigned`, `ReviewQueued`, `ReviewDecisionSubmitted`, `ReviewChangesRequested`, `ReviewSlaBreached`, `ReviewResubmitted` | `media-lake.reviews` | Reviews bridge | Notifies assignees, queue members or the requester. |
| `CommentCreated` | `media-lake.reviews` | Reviews bridge | Notifies the mentioned users. |
| `CommentCreated` | `media-lake.comments` | Comment-mention bridge | Notifies the mentioned users and the members of mentioned teams, except the author. |
| `EntityViewPublished` | `media-lake.entities` | Entity-views bridge | Notifies the author of a replaced view. Contract: `openwiki/contracts/entity-view-published.md`. |
| `CollectionGranted` | `media-lake.collections` | Collection-grants bridge | Notifies the user grantee, or the members of a team grantee, except the actor. Contract: `contracts/events/collection-granted.schema.json`. |
| `EntityViewRolledBack` | `media-lake.entities` | Entity-views bridge | Notifies the author of a replaced view. Contract: `openwiki/contracts/entity-view-rolled-back.md`. |
| `IntegrationReconnectRequired` | `media-lake.connectors` | Integration-authorization bridge | Notifies each tenant administrator that an integration's sign-in was lost, naming the connectors that use it. Schema: `contracts/events/integration-reconnect-required.schema.json`; `contracts/consumers.json` registers this consumption. |
| `TenantDeletionRequested` | `media-lake.tenants` | Tenant erasure worker, through its queue | Deletes every row of the tenant in the notifications table (`NOTIF`, `CLAIM`, `PREF`, `SUB`), found by key prefix and resumable, then publishes `TenantDataErased` with `domain` set to `notifications`. |

The recipients, titles and links of each notification are in [bridges](bridges.md).

## Related

- [Overview](overview.md)
- [Bridges](bridges.md)
- [Delivery](delivery.md)
- [Architecture](architecture.md)
- [Event-driven architecture](../../concepts/event-driven-architecture.md)
