---
type: Domain Reference
title: Reviews events
description: The events the Reviews service publishes and consumes, and who reacts to them.
status: draft
owners:
- media-platform
sources:
- id: reviews-events
  title: backend/src/reviews/domain/events.py
  resource: ../../../backend/src/reviews/domain/events.py
- id: reviews-events-worker
  title: backend/src/reviews/workers/reviews_events/handler.py
  resource: ../../../backend/src/reviews/workers/reviews_events/handler.py
- id: reviews-stack
  title: infra/stacks/review_service_stack.py
  resource: ../../../infra/stacks/review_service_stack.py
- id: notifications-stack
  title: infra/stacks/notifications_stack.py
  resource: ../../../infra/stacks/notifications_stack.py
- id: consumers
  title: contracts/consumers.json
  resource: ../../../contracts/consumers.json
---

# Reviews events

## Overview

The Reviews service publishes its events with source `media-lake.reviews` through the shared
`publish_event` helper. The helper adds the envelope fields `event_id`, `tenant_id`,
`correlation_id`, `performed_by` and a timestamp from the request context. The detail fields are in
snake case. No schema in `contracts/events/` describes a Reviews event, so the classes in
`backend/src/reviews/domain/events.py` are the definition.

Every event carries `schema_version` `"1"`. Review events carry `review_id`, `portal_id` and `step_token`. `portal_id` and `step_token` are
always null. `ReviewSubjectDecided` has no `portal_id`. The type, queue and filter update events
carry none of the three. The task token never leaves the
service.

## Delivery

The route or worker that makes a change publishes the event after the write succeeds. There is no
outbox. An event that fails to publish is not retried by the service.

## Emitted events

| Event | Published when | Main fields |
|---|---|---|
| `ReviewCreated` | A review is created. | `title`, `type_id`, `mode`, `status`, `priority`, `queue_id`, `assignees`, `due_at`, `created_by`, `created_by_type`, `on_behalf_of`, `has_subjects` |
| `ReviewAssigned` | A review arrives with assignees, or a reassignment adds assignees. | `title`, `queue_id`, `assignees`, `claimed` (always false) |
| `ReviewQueued` | A review arrives in a queue with no assignee: on creation, a move, a release, a skip, a resubmission. | `queue_id`, `title`, `priority`, `due_at`, `notify_user_ids` |
| `ReviewUpdated` | The title, instructions, priority or due date changes. | `status`, `priority`, `due_at` |
| `ReviewCancelled` | A review is cancelled by a person. | `reason`, `status` |
| `ReviewReassigned` | The assignees are replaced. | `queue_id`, `from_assignees`, `to_assignees` |
| `ReviewClaimed` | A reviewer claims a review. | `queue_id`, `claimed_by`, `expires_at` |
| `ReviewReleased` | A reviewer gives a claim back. | `queue_id`, `released_by` |
| `ReviewMoved` | A review moves to another queue. | `from_queue_id`, `to_queue_id`, `moved_by` |
| `ReviewDecisionSubmitted` | A decision finalizes a review or requests changes, or a timeout applies. | `decision`, `status`, `decided_by`, `notes`, `revision_cycle`, `title`, `requested_by`, `subject_decisions`, `change_request_ids`, `agent_execution_id` |
| `ReviewSubjectDecided` | One subject of a segmented review is decided. | `subject_key`, `ref`, `provenance`, `metadata`, `decision`, `decided_by`, `revision_cycle`, `asset_id`, `finalized` |
| `ReviewChangesRequested` | A reviewer requests changes. | `decided_by`, `notes`, `revision_cycle`, `title`, `requested_by`, `change_request_ids` |
| `ReviewResubmitted` | A review returns to `pending`. | `revision_cycle`, `notes`, `title`, `assignees`, `queue_id` |
| `AnnotationCreated` | An annotation is created. | `annotation_id`, `comment_type`, `subject_key` |
| `CommentCreated` | A comment is created. | `annotation_id`, `comment_id`, `mentions` |
| `ReviewSlaBreached` | A review passes its due date. | `due_at`, `queue_id`, `needs_staffing`, `title`, `requested_by` |
| `ReviewAssetDeleted` | A review is cancelled because its asset was deleted. | `asset_id`, `status` |
| `ReviewTypeUpdated` | A review type is created, changed or deactivated. | `type_id`, `action` |
| `ReviewQueueUpdated` | A queue is created, changed, deleted or its members change. | `queue_id`, `action` |
| `ReviewFilterUpdated` | A shared filter is created, changed or deleted. | `filter_id`, `action` |

`ReviewDecisionSubmitted` carries `decision` as `approve`, `reject`, `request_changes`,
`partially_approved` or `timed_out`.

A deadline timeout publishes `ReviewDecisionSubmitted`. It does not publish `ReviewCancelled` or a
separate timeout event. Cancelling a review in response to a deleted asset publishes
`ReviewAssetDeleted` and not `ReviewCancelled`.

## Consumed events

| Event | Source | Handled by | Effect |
|---|---|---|---|
| `AgentHumanReviewNeeded` | `media-lake.agents` | `reviews_events` | Creates a review for an agent. The schema is `contracts/events/agent-human-review-needed.schema.json`. |
| `AssetMovedToTrash` | `media-lake.assets` | `reviews_events` | Cancels every open review of the asset. |
| `AssetPermanentlyDeleted` | `media-lake.assets` | `reviews_events` | Cancels every open review of the asset. |

Both rules deliver to the `reviews-events` queue, which has a dead-letter queue after 5 receives. See
[lifecycle](lifecycle.md).

## Who reacts to Reviews events

| Consumer | Events | Effect |
|---|---|---|
| Notifications reviews bridge | `ReviewAssigned`, `ReviewQueued`, `ReviewDecisionSubmitted`, `ReviewChangesRequested`, `ReviewSlaBreached`, `ReviewResubmitted`, `CommentCreated` | Creates notifications. See [notifications](../notifications/overview.md). |
| Audit service | Every event with a `media-lake.` source | Ingests all Reviews events. See [audit](../audit/overview.md). |
| Assets `review_decision` worker | `ReviewDecisionSubmitted` | Promotes segment lanes held for an approved review. See [assets](../assets/overview.md). |

## Related

- [Overview](overview.md)
- [Audit](../audit/overview.md)
- [Architecture](architecture.md)
- [Lifecycle](lifecycle.md)
- [Decisions](decisions.md)
