---
type: Domain Topic
title: Reviews decisions
description: How a decision is submitted, validated, replayed and finalized, how segment decisions aggregate, and how checklists, change requests and pipeline callbacks work.
status: draft
owners:
- media-platform
sources:
- id: reviews-decision-routes
  title: backend/src/reviews/api/routes/decisions.py
  resource: ../../../backend/src/reviews/api/routes/decisions.py
- id: reviews-review-routes
  title: backend/src/reviews/api/routes/reviews.py
  resource: ../../../backend/src/reviews/api/routes/reviews.py
- id: reviews-state-machine
  title: backend/src/reviews/domain/state_machine.py
  resource: ../../../backend/src/reviews/domain/state_machine.py
- id: reviews-repositories
  title: backend/src/reviews/infra/repositories.py
  resource: ../../../backend/src/reviews/infra/repositories.py
- id: reviews-sfn-callback
  title: backend/src/reviews/infra/sfn_callback.py
  resource: ../../../backend/src/reviews/infra/sfn_callback.py
- id: reviews-models
  title: backend/src/reviews/domain/models.py
  resource: ../../../backend/src/reviews/domain/models.py
- id: reviews-errors
  title: backend/src/reviews/domain/errors.py
  resource: ../../../backend/src/reviews/domain/errors.py
---

# Reviews decisions

## Overview

A reviewer decides a review with `POST /reviews/{reviewId}/decision`. The route validates who may decide
and what, writes the outcome in one transaction, and then tells the waiting pipeline. The request
needs an `Idempotency-Key` header, so a client can repeat a call safely.

## Rules and behaviour

### Who may decide

The checks run in this order. The first one that fails ends the call.

1. A service principal is refused with `NOT_ASSIGNED`.
2. The effective owner of the asset is refused with `SELF_REVIEW_FORBIDDEN`. The owner is the
   assigned owner, else the uploader, else the folder owner.
3. The creator of the review is refused with `SELF_REVIEW_FORBIDDEN`, unless they hold
   `reviews:admin`.
4. The caller must be an acting assignee, or an administrator. An acting assignee is named on the
   review, holds `reviews:decide`, and, when the review is claimed, is the holder of a live claim.
   Otherwise the answer is `NOT_ASSIGNED`. Queue members are not acting assignees until they claim.
5. On an identity review the caller also needs `reviews.identity:decide`.
6. Unless the caller is an administrator, an open assignment row must exist for them.

### Request

| Field | Meaning |
|---|---|
| `decision` | `approve`, `reject` or `request_changes`. `accepted_with_notes` is reserved and answers `INVALID_DECISION`. |
| `notes` | Up to 16,000 characters. Required for `request_changes`, except an identity deferral, whose reason is in `defer.reason`. |
| `subjectKey` | Required for `approve` or `reject` on a segmented review. Refused on a review without subjects. |
| `checklist` | Optional ticks, each `{itemId, checked}`, merged into the stored checklist. |
| `identityDecision` | Required on an identity review and refused on any other. See [identity reviews](identity.md). |

The checks run in this order: idempotency replay, identity payload, the verb, whether the type allows
the verb, notes, then the review status. A disallowed verb on a final review answers
`INVALID_DECISION` before any status error. A review in `timed_out` answers `TIMEOUT_EXPIRED`.
A review in another final status answers `REVIEW_ALREADY_DECIDED`. A review in `changes_requested`
answers `REVIEW_CLOSED` until it is resubmitted.

### Idempotency

The service stores the caller, a hash of the request body and the response for 24 hours.

- A repeat with the same key, caller and body returns the stored response.
- A repeat with a different caller or body answers `IDEMPOTENCY_CONFLICT`.
- Before it returns, a replay sends the pipeline callback again if it was never delivered, and
  recreates a change request that a crash lost.
- A key that two calls take at the same time makes the later one resolve as a replay or a conflict.

### Whole-review decisions

`approve` sets `approved`, `reject` sets `rejected` and `request_changes` sets `changes_requested`.
One transaction writes four items: the review (checked against its version and a non-final status),
the immutable decision record with a checklist snapshot, the idempotency record and the closure of the
decider's assignment row. Losing the race answers `REVIEW_ALREADY_DECIDED`.

After the commit the route:

1. creates a change request for `request_changes`, with the notes as its instructions and status
   `OPEN`, and publishes `ReviewChangesRequested`;
2. resumes the waiting pipeline;
3. publishes `ReviewDecisionSubmitted`;
4. deletes both schedules when the new status is final.

The response is `201` with `reviewId`, `status`, `decision`, `decidedBy`, `revisionCycle`,
`finalized: true`, and `changeRequestIds` or `subjectDecisions` when they apply.

### Segment decisions

On a segmented review, `approve` and `reject` decide one subject. A subject is decided once. A second
decision answers `REVIEW_ALREADY_DECIDED`. `request_changes` applies to the whole review.

- A decision that leaves other subjects undecided writes the subject row, the decision record and the
  idempotency record in one transaction, raises the counts on the review, and publishes
  `ReviewSubjectDecided` with `finalized: false`. The response has `finalized: false`.
- The decision on the last subject also finalizes the review in the same transaction. The status is
  `approved` when every subject is approved, `rejected` when every subject is rejected, and
  `partially_approved` otherwise. `ReviewSubjectDecided` is published with `finalized: true` before
  `ReviewDecisionSubmitted`.
- Two reviewers who decide different subjects at once race on the review's version. The loser reads
  again and retries, up to three attempts. The retry stops with `REVIEW_ALREADY_DECIDED` when the
  subject is decided, the review is final or the cycle changed, and with `STALE_WRITE` when the
  checklist changed.

### Checklists

A type with `checklistItems` defines the items. `PUT /reviews/{reviewId}/checklist` stores ticks on the
review and needs `reviews:decide` as an acting assignee. It refuses ids that the type does not
define. Only changed items are attributed to the caller. A tick counts as work, so it moves a
`pending` review to `in_progress`.

When the type has `requiresChecklist`, `approve` and `request_changes` need every required item
ticked and answer `CHECKLIST_INCOMPLETE` otherwise. `reject` does not check the list.

### Pipeline callbacks

A review that a pipeline created holds the pipeline's Step Functions task token. Only
`infra/sfn_callback.py` uses it. After a callback succeeds, the review is stamped with
`callback_delivered_at`. A review without a token, or whose callback was delivered, sends nothing.

| Outcome | Callback |
|---|---|
| A final decision, or `request_changes` | `SendTaskSuccess` with `reviewId`, `decision`, `status`, `decidedBy`, `notes`, `revisionCycle`, and `subjectDecisions` for a segmented review. `decision` is the verb, or `partially_approved`. An identity review adds `purpose` and `identityDecision`. |
| Timeout `auto_approve` or `auto_reject` | `SendTaskSuccess` with `decidedBy: system` and `timeoutResult`. |
| Timeout `fail` | `SendTaskFailure` with error `review_timed_out`. |
| Cancellation | `SendTaskFailure` with error `review_cancelled`. |
| Asset deletion | `SendTaskFailure` with error `asset_deleted`. |

The failure cause is a JSON document of at most 32,768 characters. It carries the reason and the
decided subjects. When it does not fit, the reason is cut first, then whole subject decisions are
dropped, and `truncated` and `subjectDecisionCount` are set.

A pipeline that receives `request_changes` has no task token left, so a review that belongs to a
pipeline run cannot be resubmitted. See [lifecycle](lifecycle.md).

### Change requests

Each `request_changes` creates one change request. It stays `OPEN` until the review is resubmitted,
which resolves the requests of the finished cycle. The decision response returns their ids as
`changeRequestIds`, and the review detail lists the requests.

## Interfaces

| Route | Permission | Notes |
|---|---|---|
| `POST /reviews/{reviewId}/decision` | `reviews:decide` | Needs `Idempotency-Key`. Answers `201`. |
| `PUT /reviews/{reviewId}/checklist` | `reviews:decide` | Acting assignee. |
| `GET /reviews/{reviewId}` | `reviews:read` | Includes `decisions`, `changeRequests` and `viewer`. |

## Errors

| Code | Status | Cause |
|---|---|---|
| `INVALID_DECISION` | 422 | An unknown or reserved verb, a verb the type does not allow, or an identity decision that contradicts the verb. |
| `VALIDATION_ERROR` | 422 | A missing `Idempotency-Key`, missing notes, a bad `subjectKey`, unknown checklist items. |
| `CHECKLIST_INCOMPLETE` | 422 | A required checklist item is not ticked. |
| `SELF_REVIEW_FORBIDDEN` | 422 | The caller owns the asset or created the review. |
| `NOT_ASSIGNED` | 403 | The caller is not an acting assignee. |
| `FORBIDDEN` | 403 | An identity review without `reviews.identity:decide`. |
| `IDEMPOTENCY_CONFLICT` | 409 | The key was used with a different caller or body. |
| `REVIEW_ALREADY_DECIDED` | 409 | The review or subject is already decided. |
| `REVIEW_CLOSED` | 409 | The review is waiting for resubmission, or changed during the call. |
| `TIMEOUT_EXPIRED` | 410 | The review timed out. |
| `STALE_WRITE` | 409 | The checklist changed while a segment decision was in flight. |

## Limits

| Limit | Value |
|---|---|
| Notes | 16,000 characters |
| Checklist ticks per request | 50 |
| Idempotency record lifetime | 24 hours |
| Segment decision attempts | 3 |
| Failure cause size | 32,768 characters |

## Related

- [Overview](overview.md)
- [Lifecycle](lifecycle.md)
- [Identity reviews](identity.md)
- [Access](access.md)
- [Events](events.md)
