---
type: Domain Topic
title: Reviews lifecycle
description: How a review is created, the statuses it moves through, how deadlines and timeouts apply, and how it is updated, resubmitted, cancelled or closed by a deleted asset.
status: draft
owners:
- media-platform
sources:
- id: reviews-services
  title: backend/src/reviews/domain/services.py
  resource: ../../../backend/src/reviews/domain/services.py
- id: reviews-state-machine
  title: backend/src/reviews/domain/state_machine.py
  resource: ../../../backend/src/reviews/domain/state_machine.py
- id: reviews-routes
  title: backend/src/reviews/api/routes/reviews.py
  resource: ../../../backend/src/reviews/api/routes/reviews.py
- id: reviews-scheduled
  title: backend/src/reviews/workers/reviews_scheduled/handler.py
  resource: ../../../backend/src/reviews/workers/reviews_scheduled/handler.py
- id: reviews-events-worker
  title: backend/src/reviews/workers/reviews_events/handler.py
  resource: ../../../backend/src/reviews/workers/reviews_events/handler.py
- id: reviews-scheduler
  title: backend/src/reviews/infra/scheduler.py
  resource: ../../../backend/src/reviews/infra/scheduler.py
- id: reviews-sfn-callback
  title: backend/src/reviews/infra/sfn_callback.py
  resource: ../../../backend/src/reviews/infra/sfn_callback.py
---

# Reviews lifecycle

## Overview

A review starts `pending`, becomes `in_progress` when someone starts work, and ends in a final
status. The state machine in `domain/state_machine.py` lists the allowed transitions, and every
status write is a conditional update that names the statuses it may start from. A transition the
machine forbids is refused.

## Rules and behaviour

### Creation

`POST /reviews` serves users and pipeline nodes. The `reviews-events` worker uses the same
creation sequence for agent requests. The sequence runs these steps in order:

1. Validate the title (1 to 255 characters), exactly one asset, the subject cap, at most 50
   assignees and the grace value.
2. Resolve the review type. A missing built-in type is created first. An inactive type is refused.
3. Check that the asset exists.
4. Check for duplicates.
5. Refuse the asset owner as an assignee.
6. Resolve the queue and the overdue grace.
7. Compute the deadline.
8. Create the two schedules.
9. Write the review and its assignment rows in one transaction, conditional on the review not
   existing.
10. Publish `ReviewCreated`, then `ReviewAssigned` for a review with assignees or `ReviewQueued` for
    one without.

If the write fails and a consistent read shows the review absent, the schedules are deleted. If
that cannot be confirmed, they stay. A schedule for a missing review does nothing when it fires.

| Value | Resolution |
|---|---|
| Queue | The request, else the review type's default queue, else `general`. An unknown queue answers `QUEUE_NOT_FOUND`. |
| Priority | The request, else the review type's default. |
| Deadline hours | The type's `default_sla_hours` times the priority factor: `urgent` 0.25, `high` 0.5, `normal` 1, `low` 1.5. |
| `due_at` | The request, which must lie in the future, else the current time plus the deadline hours. The API stores instants as UTC with second precision. The agent path stores its default deadline with microseconds. |
| Overdue grace | The request, else the queue, else the review type, else 24 hours. |
| `timeout_at` | `due_at` plus the grace. |
| Creator | A user's id; `service:workflow:{pipelineId}` for a workflow; `service:agent:{agentId}` for an agent that calls the API, and the bare `agent_id` of the event for an agent request; `service:{principal}` for another service. |

A review that carries subjects can use only `timeoutAction: fail`. A review without subjects may use
`fail`, `auto_approve` or `auto_reject`. An agent request always uses `fail`.

A non-service caller cannot set `workflowExecutionId`, `stepToken`, `pipelineId`, `agentId` or
`agentExecutionId`. A review with an identity purpose requires `entities:update` unless the caller is
a service principal. An `identity.merge` review defaults to mode `comparison`.

### Duplicates

The service looks up open reviews of the same type on the same asset through the asset index.

- A request with a `workflowExecutionId` collides only with a review of the same execution and the
  same subject. The collision is refused even with `allowDuplicate`. A retry that carries the same
  `stepToken` as the stored review returns that review with `201` instead of an error.
- Without a `workflowExecutionId`, a review of the same subject is refused unless `allowDuplicate` is
  true. A review is not a duplicate of another when they are about different people.
- The subject of an asset review is none. For an identity naming review it is the candidate cluster in a
  run. For a merge review it is the sorted pair of entities.
- A review in `changes_requested` counts as open.

### Starting work

A review moves from `pending` to `in_progress` when an acting assignee writes an annotation, a
comment or a checklist tick. A claim also sets `in_progress`. A write by a creator or a mentioned
user does not change the status.

### Deadlines

Each review has two schedules, one for `due_at` and one for `timeout_at`. Each carries a random
reference stored on the review. A fire changes nothing unless its reference matches the stored
one for its kind, the stored instant has passed, and the review is not in a status that finalizes a
decision. A stale schedule therefore cannot act on a later cycle.

| Fire | Effect |
|---|---|
| Deadline (`sla`) | Sets `is_overdue` and `sla_breached_at` once, sets `needs_staffing` when the review has no assignee and its queue has no members, and publishes `ReviewSlaBreached`. |
| Timeout, `fail` | Sets status `timed_out`, fails a waiting pipeline with `review_timed_out`, and records the decided subjects. |
| Timeout, `auto_approve` or `auto_reject` | Sets status `approved` or `rejected` with `decided_by` set to `system` and resumes a waiting pipeline with that verb. |

A timeout retries a lost version race up to three times. It deletes both schedules and publishes
`ReviewDecisionSubmitted` with the verb `approve`, `reject` or `timed_out`.

An update of the due date, a resubmission and an identity deferral replace both schedules with new
references. If the following write fails, the schedules are put back to the stored instants.

### Update

`PUT /reviews/{reviewId}` changes the title, instructions, priority or due date. Only the creator or a
holder of `reviews:admin` may call it, and not on a final review. A new due date must lie in the
future. It moves `timeout_at`, clears the overdue flag and the breach stamp, and replaces both
schedules. A new priority or due date also rewrites the sort keys of the open assignment rows.
The route publishes `ReviewUpdated`.

### Resubmit

`POST /reviews/{reviewId}/resubmit` takes a review from `changes_requested` back to `pending`. The
requester, the asset owner or a holder of `reviews:admin` may call it, and the caller needs
`reviews:create`.

- A review that belongs to a pipeline run that already continued refuses resubmission, because its
  task token was spent when changes were requested.
- The revision cycle rises by one. The type's `max_revision_cycles` limit applies, and the call
  answers `LIMIT_EXCEEDED` past it.
- A new deadline is computed from the type and the priority, both schedules are replaced, the
  checklist is cleared, and the decision of the previous cycle, staffing flag, claim and overdue flags are removed.
  A segmented review starts the cycle with no subject decided.
- Assignment rows close when changes are requested. Resubmission reopens them, and change requests of
  the closed cycle become resolved.
- A review with no assignee returns to its queue with a `ReviewQueued` event.

### Cancellation

`DELETE /reviews/{reviewId}` cancels a review that is not final. The creator or a holder of
`reviews:delete` may call it, with an optional `reason`. It moves the review to `cancelled`, fails
a waiting pipeline with `review_cancelled`, deletes both schedules and publishes `ReviewCancelled`.
The route answers `204`.

### Deleted assets

The `reviews-events` worker reacts to `AssetMovedToTrash` and `AssetPermanentlyDeleted`. It cancels
every review that references the asset and is not final, with reason `asset_deleted`. It fails a
waiting pipeline with `asset_deleted`, deletes the schedules and publishes `ReviewAssetDeleted`.
Annotations are kept. A review that keeps changing under the worker makes the message fail so
that it is retried.

### Agent requests

The worker maps an `AgentHumanReviewNeeded` event to a creation command, with creator type `agent`.
It requires `asset_ids` (or `asset_id`) and `type_id` and takes `queue_id`, `assignees`, `title`
and `agent_context` (stored as the instructions). A missing field fails the message, which is retried
and then moved to the dead-letter queue. The worker takes the asset ids from the event. It also accepts `suggested_assignee` or
`suggestedAssignee`, defaults the title to "Agent-requested review", and reads `on_behalf_of` or
`performed_by` for the requester. A message without `tenant_id` fails. It never reads `priority`,
`due_at` or `overdue_grace_hours` from the event.

## States and transitions

```mermaid
stateDiagram-v2
    [*] --> pending: create
    pending --> in_progress: first work
    pending --> approved: decide
    pending --> rejected: decide
    pending --> partially_approved: last subject
    pending --> changes_requested: request changes
    in_progress --> approved: decide
    in_progress --> rejected: decide
    in_progress --> partially_approved: last subject
    in_progress --> changes_requested: request changes
    changes_requested --> pending: resubmit
    pending --> timed_out: timeout
    in_progress --> timed_out: timeout
    pending --> cancelled: cancel
    in_progress --> cancelled: cancel
    changes_requested --> cancelled: cancel
    approved --> [*]
    rejected --> [*]
    partially_approved --> [*]
    timed_out --> [*]
    cancelled --> [*]
```

The diagram shows the statuses of a review. `approved`, `rejected`, `partially_approved`,
`timed_out` and `cancelled` are final. A review in `changes_requested` cannot time out or be
decided, because a pipeline's task token was spent by the request for changes.

`changes_requested` counts as a status that finalizes a decision. Moving into it closes the
remaining assignment rows, and a deadline fire does nothing to it.

## Interfaces

| Route | Permission | Notes |
|---|---|---|
| `POST /reviews` | `reviews:create` | Creates a review. Answers `201`. |
| `GET /reviews` | `reviews:list` | Lists reviews from the search index. See [data model](data-model.md). |
| `GET /reviews/{reviewId}` | `reviews:read` | Detail with change requests, decisions and `viewer`. |
| `PUT /reviews/{reviewId}` | `reviews:update` | Creator or admin. |
| `DELETE /reviews/{reviewId}` | `reviews:read` at the edge | Creator or `reviews:delete`. |
| `POST /reviews/{reviewId}/resubmit` | `reviews:create` | Requester, asset owner or admin. |

`GET /reviews` takes `status`, `type` or `typeId`, `priority`, `assetId`, `queueId`, `q` (or
`search`) and `requestedBy`. `requestedBy=me` lists the caller's own requests. Another user's id needs
`reviews:admin`. `pageSize` defaults to 20 and has a maximum of 100. When `requestedBy` is set, the
response carries `meta.summary` with tallies by status and the counts of overdue, unassigned and
unstaffed reviews.

## Errors

| Code | Status | Cause |
|---|---|---|
| `REVIEW_NOT_FOUND` | 404 | The review does not exist in the tenant. |
| `REVIEW_TYPE_NOT_FOUND` | 404 | The type does not exist. |
| `ASSET_NOT_FOUND` | 404 | The asset does not exist. |
| `QUEUE_NOT_FOUND` | 404 | The queue does not exist. |
| `VALIDATION_ERROR` | 422 | A field failed validation, including a due date in the past, an inactive type and a segmented review with an automatic timeout. |
| `LIMIT_EXCEEDED` | 422 | Too many subjects or assignees, or the revision limit. |
| `SELF_REVIEW_FORBIDDEN` | 422 | The asset owner is among the assignees. |
| `NO_VALID_REVIEWERS` | 422 | The asset owner is the only assignee. |
| `DUPLICATE_REVIEW` | 409 | An open review of the same type and subject exists. |
| `REVIEW_CLOSED` | 409 | The review is final, or changed during the call. |
| `INVALID_TRANSITION` | 409 | The state machine forbids the status change. |
| `FORBIDDEN` | 403 | The caller lacks the permission or the object-level right. |

## Limits

| Limit | Value |
|---|---|
| Subjects per review | `deployment.max_review_subjects`, 500 by default |
| Assignees per review | 50 |
| Revision cycles | The type's `max_revision_cycles`, default 10 |
| Overdue grace | 0 to 720 hours |
| Timeout retries on a lost race | 3 |

## Related

- [Overview](overview.md)
- [Queues](queues.md)
- [Decisions](decisions.md)
- [Events](events.md)
- [Data model](data-model.md)
