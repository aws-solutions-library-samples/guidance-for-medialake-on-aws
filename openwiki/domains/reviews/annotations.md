---
type: Domain Topic
title: Reviews annotations and comments
description: How reviewers attach annotations to a review, how threaded comments and mentions work, and which writes the review's status and cycle allow.
status: draft
owners:
- media-platform
sources:
- id: reviews-annotation-routes
  title: backend/src/reviews/api/routes/annotations.py
  resource: ../../../backend/src/reviews/api/routes/annotations.py
- id: reviews-comment-routes
  title: backend/src/reviews/api/routes/comments.py
  resource: ../../../backend/src/reviews/api/routes/comments.py
- id: reviews-access
  title: backend/src/reviews/domain/access.py
  resource: ../../../backend/src/reviews/domain/access.py
- id: reviews-models
  title: backend/src/reviews/domain/models.py
  resource: ../../../backend/src/reviews/domain/models.py
- id: reviews-api-models
  title: backend/src/reviews/api/models.py
  resource: ../../../backend/src/reviews/api/models.py
---

# Reviews annotations and comments

## Overview

An annotation is a note by an acting reviewer on the whole asset, on a time range or point, or on a
region. A comment is a reply in an annotation's thread. Annotations belong to a revision cycle.
Comments are open to every participant of the review.

## Rules and behaviour

### Annotations

- **Who writes.** Only an acting assignee or an administrator may create or update an annotation. The
  caller needs `reviews:decide`, and the asset owner is refused. When the review is claimed, only the holder of a
  live claim writes. A creation moves a `pending` review to `in_progress`.
- **Who reads.** Any participant with read access lists annotations. The list takes `status` and
  `revisionCycle` filters and is not paged. A `revisionCycle` that is not a number is not validated
  and may answer a server error.
- **Types and extents.** `comment_type` is `ASSET`, `TIMECODE` or `REGION`. `ASSET` carries no extent.
  `TIMECODE` needs a `time_range` or `time_point` extent, and `REGION` needs a `region` extent. Either
  of the two may carry a `page_range` extent, for documents. The shared reference parser validates
  the extent. `frameContext` may carry `frameRate`, `frameRateMode` and `dropFrame` for video.
- **Subject.** An annotation may carry a `subjectKey`. A key that is not on the review is logged and
  accepted.
- **Edits.** `PUT` changes the body or the status, `OPEN` or `RESOLVED`. Only the author may change the
  body. Any acting assignee may change the status. `DELETE` is for the author who is also an acting
  assignee.
- **Cycles.** An annotation keeps the revision cycle it was created in. Annotations of an earlier cycle
  are read-only and answer `REVIEW_CLOSED`.
- **Concurrency.** A write is a transaction that checks the review is not final and is still in the
  same cycle. An update or delete also checks that the annotation is unchanged since it was read. A
  failed check answers `STALE_WRITE`.
- **Final reviews.** An annotation cannot be created, edited or deleted on a final review.
- **Missing annotation.** An unknown annotation id answers `VALIDATION_ERROR` with the field
  `annotationId`.

Creating an annotation publishes `AnnotationCreated`. Creating an annotation by the holder of a claim renews the
claim. Update and delete do not.

### Comments

- **Who writes.** A participant who holds `reviews:read`, or an administrator. Participants are the
  assignees, the members of the review's queue, the creator and mentioned users. A comment by an acting
  assignee moves a `pending` review to `in_progress`. A comment by anyone else does not.
- **Threads.** A comment may name a `parentCommentId` in the same annotation. Depth is the parent's depth
  plus one and stops at 3. Deeper replies stay at depth 3.
- **Mentions.** A comment may mention up to 50 distinct user ids. Each mentioned id is added to the
  review's `mentioned_users`, which gives that user read and comment access to the review. The service
  does not check that a mentioned id belongs to a user of the tenant.
- **Edits.** Only the author edits or deletes a comment, and only while they can still comment on the
  review. The edit is checked against the comment's last update.
- **Final reviews.** Threads are frozen on a final review. Create, edit and delete answer
  `REVIEW_CLOSED`.

Creating a comment publishes `CommentCreated` with the mentions.

## Interfaces

| Route | Permission | Notes |
|---|---|---|
| `POST /reviews/{reviewId}/annotations` | `reviews:decide` | Acting assignee. |
| `GET /reviews/{reviewId}/annotations` | `reviews:read` | Participant. |
| `PUT /reviews/{reviewId}/annotations/{annotationId}` | `reviews:decide` | Acting assignee. |
| `DELETE /reviews/{reviewId}/annotations/{annotationId}` | `reviews:decide` | Author. |
| `GET`, `POST /reviews/{reviewId}/annotations/{annotationId}/comments` | `reviews:read` | Participant. |
| `PUT`, `DELETE /reviews/{reviewId}/annotations/{annotationId}/comments/{commentId}` | `reviews:read` | Author. |

## Errors

| Code | Status | Cause |
|---|---|---|
| `FORBIDDEN` | 403 | The caller is not an acting assignee, not a participant, or not the author. |
| `REVIEW_CLOSED` | 409 | The review is final, or the annotation belongs to an earlier cycle. |
| `STALE_WRITE` | 409 | The review moved to another status or cycle, or the item changed since it was read. |
| `VALIDATION_ERROR` | 422 | A bad extent, a missing annotation, comment or parent. |
| `LIMIT_EXCEEDED` | 422 | The annotation or comment count limit. |

## Limits

| Limit | Value |
|---|---|
| Annotations per review | 1,000 |
| Comments per annotation | 100 |
| Comment depth | 3 |
| Mentions per comment | 50 |
| Annotation and comment body | 32,000 characters |

## Related

- [Overview](overview.md)
- [Access](access.md)
- [Decisions](decisions.md)
- [Lifecycle](lifecycle.md)
