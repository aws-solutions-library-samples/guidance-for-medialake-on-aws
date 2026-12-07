---
type: Domain Topic
title: Reviews queues, filters and types
description: How queues, members, claims, Next, reassignment, saved filters, review types and the people directory work.
status: draft
owners:
- media-platform
sources:
- id: reviews-queue-routes
  title: backend/src/reviews/api/routes/queues.py
  resource: ../../../backend/src/reviews/api/routes/queues.py
- id: reviews-review-routes
  title: backend/src/reviews/api/routes/reviews.py
  resource: ../../../backend/src/reviews/api/routes/reviews.py
- id: reviews-filter-routes
  title: backend/src/reviews/api/routes/filters.py
  resource: ../../../backend/src/reviews/api/routes/filters.py
- id: reviews-type-routes
  title: backend/src/reviews/api/routes/types.py
  resource: ../../../backend/src/reviews/api/routes/types.py
- id: reviews-directory-route
  title: backend/src/reviews/api/routes/directory.py
  resource: ../../../backend/src/reviews/api/routes/directory.py
- id: reviews-system-queues
  title: backend/src/reviews/domain/system_queues.py
  resource: ../../../backend/src/reviews/domain/system_queues.py
- id: reviews-system-types
  title: backend/src/reviews/domain/system_types.py
  resource: ../../../backend/src/reviews/domain/system_types.py
- id: reviews-repositories
  title: backend/src/reviews/infra/repositories.py
  resource: ../../../backend/src/reviews/infra/repositories.py
---

# Reviews queues, filters and types

## Overview

Every review lives in one queue. A queue has members, who see its reviews and claim them. A review
type sets a review's defaults. A saved filter is a stored search. The people directory feeds the
pickers on review screens.

## Rules and behaviour

### Queues

- A review has one `ASSIGNMENT#QUEUE#{queueId}` row, and one `ASSIGNMENT#USER#{userId}` row per
  assignee. Both carry GSI2 keys while open, so a queue's contents and a person's My Reviews are
  both direct index reads. Teams are never assignees. They reach work as queue members.
- The system queues `general` and `identity` are written on first use. A queue write that an
  administrator made is never overwritten by the seeding. A new queue has no members, and only
  administrators see it until members are added.
- A queue is visible to administrators and to its members. A caller is a member directly or through
  a team in the `custom:teams` claim. A queue that the caller cannot see answers `404`.
- `PUT /reviews/queues/{queueId}` replaces the queue settings and needs `expectedVersion`. A system queue
  cannot be renamed. `DELETE` refuses a system queue and a queue with open reviews. It deletes the
  queue first and then its member rows. The version comes from `expectedVersion` in the query, or
  from the stored queue when that value is missing or not a number.
- `PUT /reviews/queues/{queueId}/members` sets the members to exactly the given set, conditional on
  `expectedVersion`. It checks each user and team against the people directory and refuses
  unknown ones. It bumps the queue version. A change of more than 100 rows is written in several
  transactions.
- `GET /reviews/queues` lists the queues the caller can see, system queues first, each with its
  members, an `isMember` flag and tallies from the search index. When the index is unavailable the
  tallies are missing and the list is still returned. A service principal receives only the id, name
  and system flag of every queue.

### Claims

A claim makes the caller the only assignee for a lease. `POST /reviews/{reviewId}/claim` runs one
transaction that sets the assignees to the caller, sets `claim_user_id` and `claim_expires_at`
(the current time plus the queue's `claim_lease_minutes`), sets the status to `in_progress`, clears the staffing
flag and writes the caller's assignment row. It closes the row of a previous holder whose claim
lapsed.

- The review must be `pending` or `in_progress`, at the version that was read. It must be
  unassigned, held by a lapsed claim, or already claimed by the caller, whose claim is then renewed.
- The caller needs `reviews:decide` and must be a member of the queue or an administrator. The
  asset owner and the requester cannot claim, and neither can a service principal. A review whose
  claim is held by someone else answers `CLAIM_TAKEN`.
- Creating an annotation or a comment, or updating the checklist, renews the lease. Edits and
  deletes do not.
- A claim on a final review answers `REVIEW_CLOSED`. A claim denied to the owner, the requester, a
  non-member, a caller without `reviews:decide` or a service principal answers `FORBIDDEN`, with the
  reason in the message.
- `POST /reviews/{reviewId}/release` gives the review back to its queue. Only the holder of a live claim may
  call it.
- `POST /reviews/{reviewId}/skip` needs a reason. A current assignee who holds the claim releases it, and
  the row closes as `skipped`. Another assignee is removed from the assignee list and the row closes
  as `skipped`. A review left without an assignee is announced to its queue again.

### Next

`POST /reviews/queues/{queueId}/next` needs `reviews:decide` and queue membership or administrator rights.
It reads the queue partition in priority and deadline order, 25 reviews at a time and at most four
pages. For each candidate it skips a review with a live claim or with assignees, a review the caller
created (unless an administrator), a review the caller deferred until a later time, and a review the
caller already holds. It claims the first remaining review and returns it. When nothing can be taken
it returns an empty object, not an error.

The asset-owner check runs when the claim is made. A caller who owns the asset of a candidate
receives `FORBIDDEN` for the whole call and does not skip to the next candidate.

### Reassign and move

- `POST /reviews/{reviewId}/reassign` needs `reviews:assign`. It replaces the assignees in one
  transaction. An empty list returns the review to its queue. A claim is cleared. A removed
  assignee's row closes as `reassigned`.
- The caller must be the creator, an administrator, a current assignee or a member of the queue. Only
  the creator or an administrator may name themselves. Other callers claim the review instead.
- The asset owner cannot be named.
- `POST /reviews/{reviewId}/move` needs `reviews:assign`. The caller must be the creator, an administrator
  or a member of the current queue. The target queue must exist, and a system queue is created when
  missing. The review leaves the old queue, loses its claim and assignees, and the event
  `ReviewMoved` is followed by an arrival announcement in the new queue.
- Both routes accept `expectedVersion` and answer `STALE_WRITE` when it differs from the stored
  version. A final review answers `REVIEW_CLOSED`. A review in
  `changes_requested` answers `STALE_WRITE`.

A review that arrives in a queue without assignees publishes `ReviewQueued` with the queue's user
members. A review with assignees publishes `ReviewAssigned`.

### Saved filters

A filter stores criteria: review types, priorities, queues, statuses and an assignee mode (`any`,
`me` or `unassigned`). The criteria are compiled into a query at read time, and they never widen
visibility.

- The system filters `my-reviews` and `all-reviews` are written on first use. `my-reviews` reads
  the caller's open assignment rows. `all-reviews` is visible to administrators only. System
  filters cannot be changed or deleted.
- A filter is `private` to its owner or `shared`. Anyone with `reviews:read` can create a private
  filter, up to 100 per owner. A shared filter needs `reviews:admin` to create or edit. A private
  filter is edited by its owner. A shared one is edited by administrators.
- `GET /reviews/filters` returns the visible filters with a count and an `editable` flag.
  `GET /reviews/filters/{filterId}/reviews` returns the contents of a filter, bounded by the caller's
  visibility, and `q` searches titles and instructions.
- Changes to a shared filter publish `ReviewFilterUpdated`. Private ones publish nothing.

### Review types

- The built-in types are written when first needed: on a listing, a creation that names one, or an
  update. They are `general`, `editorial`, `technical_qc`, `legal_compliance`, `creative_feedback`,
  `identity` and `identity_merge`. Their default deadlines are 24, 24, 12, 48, 24, 72 and 72 hours.
  The first five use the `general` queue and the two identity types use `identity`. A built-in type
  that an administrator changed is not rewritten.
- `POST /reviews/types` creates a type, `PUT` replaces it and `DELETE` deactivates it. All need
  `reviews:admin`. A type is never removed, so reviews that already use the type keep it.
- Updating a built-in type changes only `isActive`, `defaultQueueId` and `overdueGraceHours`.
  Deleting a built-in type answers `FORBIDDEN`.
- A type needs at least one allowed decision. `allowedDecisions` holds `approve`, `reject` and
  `request_changes`. A type with a checklist and `requiresChecklist` blocks approval and requests
  for changes until the required items are ticked.
- Each change publishes `ReviewTypeUpdated` with the action `create`, `update` or `deactivate`.

### People directory

`GET /reviews/directory` returns the tenant's users (id, display name, email) and teams (id, name)
to any holder of `reviews:read`. The Reviews function reads both lists on its own identity,
`reviews-service`, which holds only the two list capabilities. Callers need no `users:list` or
`teams:list`. The result is cached for 60 seconds per tenant and sorted by name. An empty user list
answers `503` with `SERVICE_UNAVAILABLE`, never an empty picker.

## Interfaces

| Route | Permission | Notes |
|---|---|---|
| `GET /reviews/queues`, `GET /reviews/queues/{queueId}` | `reviews:read` | Visible queues only. |
| `POST /reviews/queues`, `PUT`, `DELETE` | `reviews:admin` | Version-guarded writes. |
| `GET /reviews/queues/{queueId}/members` | `reviews:read` | Visible queues only. A non-member gets 404. |
| `PUT /reviews/queues/{queueId}/members` | `reviews:admin` | Replaces the set. |
| `GET /reviews/queues/{queueId}/reviews` | `reviews:read` | `assigned=true` or `false` filters by assignment. |
| `POST /reviews/queues/{queueId}/next` | `reviews:decide` | Claims the first takeable review. |
| `POST /reviews/{reviewId}/claim`, `release`, `skip` | `reviews:decide` | |
| `POST /reviews/{reviewId}/reassign`, `move` | `reviews:assign` | |
| `GET`, `POST /reviews/filters`; `PUT`, `DELETE /reviews/filters/{filterId}` | `reviews:read` | Handlers add ownership and admin checks. |
| `GET /reviews/filters/{filterId}/reviews` | `reviews:read` | |
| `GET`, `POST /reviews/types`; `PUT`, `DELETE /reviews/types/{typeId}` | `reviews:read` to list, `reviews:admin` to write | |
| `GET /reviews/directory` | `reviews:read` | |

## Errors

| Code | Status | Cause |
|---|---|---|
| `QUEUE_NOT_FOUND` | 404 | The queue does not exist or the caller cannot see it. |
| `QUEUE_NOT_EMPTY` | 409 | The queue has open reviews. |
| `SYSTEM_RESOURCE` | 409 | A system queue or filter was renamed, changed or deleted. |
| `CLAIM_TAKEN` | 409 | Someone else holds the review. |
| `STALE_WRITE` | 409 | The version differs from the stored one. |
| `REVIEW_CLOSED` | 409 | A claim, reassign or move on a final review. |
| `FORBIDDEN` | 403 | A claim the caller may not make. The message gives the reason. |
| `INVALID_CURSOR` | 400 | A list cursor is not valid. Applies to review, queue and filter lists. |
| `SEARCH_UNAVAILABLE` | 503 | The search index cannot answer a list. |
| `FILTER_NOT_FOUND` | 404 | The filter does not exist or is not visible. |
| `REVIEW_TYPE_NOT_FOUND` | 404 | The type does not exist. |
| `NOT_ASSIGNED` | 403 | The caller holds no claim to release. |
| `LIMIT_EXCEEDED` | 422 | A queue, member or filter count limit. |
| `VALIDATION_ERROR` | 422 | An unknown member, a missing `expectedVersion`, a duplicate queue or type id. |
| `FORBIDDEN` | 403 | The caller may not act on the queue, filter or review. |
| `SERVICE_UNAVAILABLE` | 503 | The people directory returned no users. |

## Limits

| Limit | Value |
|---|---|
| Queues per tenant | 100 |
| Users per queue | 100 |
| Teams per queue | 50 |
| Claim lease | 5 to 480 minutes, default 30 |
| Filters per owner | 100 |
| Next scan | 4 pages of 25 reviews |
| Directory cache | 60 seconds |
| Checklist items per type | 50 |
| Type deadline | Above 0 and at most 8,760 hours |

## Related

- [Overview](overview.md)
- [Lifecycle](lifecycle.md)
- [Access](access.md)
- [Data model](data-model.md)
