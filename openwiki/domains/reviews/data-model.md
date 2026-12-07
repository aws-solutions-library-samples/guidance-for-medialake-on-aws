---
type: Domain Topic
title: Reviews data model
description: The keys, items and indexes of the reviews table, and the search projection built from it.
status: draft
owners:
- media-platform
sources:
- id: reviews-keys
  title: backend/src/reviews/infra/keys.py
  resource: ../../../backend/src/reviews/infra/keys.py
- id: reviews-models
  title: backend/src/reviews/domain/models.py
  resource: ../../../backend/src/reviews/domain/models.py
- id: reviews-repositories
  title: backend/src/reviews/infra/repositories.py
  resource: ../../../backend/src/reviews/infra/repositories.py
- id: reviews-indexer
  title: backend/src/reviews/workers/reviews_indexer/handler.py
  resource: ../../../backend/src/reviews/workers/reviews_indexer/handler.py
- id: data-plane-stack
  title: infra/stacks/data_plane_stack.py
  resource: ../../../infra/stacks/data_plane_stack.py
---

# Reviews data model

## Overview

The service stores every record in one DynamoDB table named `reviews`. The table is owned by the
data plane stack and encrypted with the platform's customer-managed key. Its stream carries new
and old images to the indexer. The attribute `ttl` expires idempotency records. Every
partition key starts with `TENANT#{tenantId}#`, and any id that contains `#` is refused at write
time.

## Rules and behaviour

### Items

| Item | Partition key | Sort key | Content |
|---|---|---|---|
| Review | `TENANT#{tenantId}#REVIEW#{reviewId}` | `METADATA` | The review: status, queue, assignees, claim, deadlines, counts, purpose, payloads, task token and callback stamp. |
| Queue row | same | `ASSIGNMENT#QUEUE#{queueId}` | One per review. Names the queue the work lives in. |
| User row | same | `ASSIGNMENT#USER#{userId}` | One per assignee. States: `active`, `done`, `skipped`, `superseded`, `reassigned`. |
| Subject | same | `SUBJECT#{subjectKey}` | The subject's definition and, once decided, its decision. |
| Decision | same | `DECISION#{userId}#{decidedAt}#{nonce}` | One immutable record per decision, with a checklist snapshot. |
| Annotation | same | `ANNOTATION#{annotationId}` | An annotation on the review. |
| Change request | same | `CHANGE_REQUEST#{id}` | Instructions created by `request_changes`. |
| Idempotency | same | `IDEMPOTENCY#{key}` | Caller, request hash and cached response, for 24 hours. |
| Comment | `TENANT#{tenantId}#ANNOTATION#{annotationId}` | `COMMENT#{commentId}` | A comment in an annotation's thread. |
| Review type | `TENANT#{tenantId}#REVIEW_TYPES` | `TYPE#{typeId}` | A review type. |
| Queue | `TENANT#{tenantId}#REVIEW_QUEUES` | `QUEUE#{queueId}` | A queue and its `version`. |
| Queue member | `TENANT#{tenantId}#REVIEW_QUEUES` | `QMEMBER#{queueId}#USER#{memberId}` or `QMEMBER#{queueId}#TEAM#{memberId}` | One member of a queue. |
| Filter | `TENANT#{tenantId}#REVIEW_FILTERS` | `FILTER#{filterId}` | A saved filter. |

The review item keeps only `subject_counts` for subjects. Their definitions and decisions live in
the `SUBJECT#` rows. Queue member rows use the prefix `QMEMBER#` and not `QUEUE#`, so a listing of
queues never reads a member as a queue.

### Indexes

| Index | Partition key | Sort key | Rows | Serves |
|---|---|---|---|---|
| GSI2 | `TENANT#{tenantId}#ASSIGNEE#USER#{userId}` or `TENANT#{tenantId}#QUEUE#{queueId}` | `P{0-3}#DUE#{dueAt}#REVIEW#{reviewId}` | Assignment rows, only while the row is `active` | My Reviews, a queue's contents and Next. |
| GSI4 | `TENANT#{tenantId}#ASSET#{assetId}` | `REVIEW#{reviewId}#STATUS#{status}` | The review item | Duplicate detection and the asset-deletion fan-out. |

Priority is stored as an ordinal so it sorts correctly: `urgent` is `P0`, `high` `P1`, `normal`
`P2` and `low` `P3`. A review without a due date sorts after every dated review. A row carries its
GSI2 keys only while it is open. Closing a row removes them, so the row leaves the index and stays
on the table for audit. Every status write also rewrites the review's `GSI4SK`.

### Writes

Creation, claim, release, reassign, move and decision are DynamoDB transactions. Each checks the
review's `version`, and assignment changes and claims also require the status to be `pending` or
`in_progress`. Status changes and resubmission are single conditional updates on `version` and on
the source status. A write that loses a race returns `STALE_WRITE` or a closed-review error. See
[lifecycle](lifecycle.md).

Annotation and comment writes run in a transaction with a check that the review is not in a
terminal status and is still in the same revision cycle, so a write cannot land on a finished
review or on an earlier cycle.

### Search projection

The indexer writes one document per review into the `reviews-0001` index, keyed by `review_id`.
The document carries the title, type, mode, status, priority label and ordinal, due date and
overdue flag, requester, queue, assignees, claim holder, mentioned users, asset ids, revision
cycle, segment labels and keys, subject counts, the staffing flag and the item `version`. A
finished review also carries `decided_by` and `decision`.

A write replaces a document unless the indexed `version` is higher. The overdue flag in a document
is computed when the document is written, and a document is not rewritten as time passes. The
deadline worker sets the stored `is_overdue` flag, which rewrites the document. See
[lifecycle](lifecycle.md).

The index serves `GET /reviews`, a saved filter's contents, queue counts, filter counts and the
`meta.summary` tallies. My Reviews, queue contents and Next read GSI2 directly and never use the
index. When the index is unavailable, the routes that need it answer `503` with
`SEARCH_UNAVAILABLE`. There is no table fallback.

## Interfaces

The keys are internal. Clients see the wire shapes in [API](api.md).

## Errors

| Code | Status | Cause |
|---|---|---|
| `STALE_WRITE` | 409 | A version check failed. |
| `INVALID_CURSOR` | 400 | A page cursor could not be decoded. |
| `SEARCH_UNAVAILABLE` | 503 | The reviews index did not answer. |

## Related

- [Overview](overview.md)
- [Lifecycle](lifecycle.md)
- [Queues](queues.md)
- [Persistence and projection planes](../../concepts/persistence-projection-planes.md)
