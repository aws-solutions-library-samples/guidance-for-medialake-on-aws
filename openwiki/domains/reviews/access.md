---
type: Domain Topic
title: Reviews access rules
description: Which permissions and object-level rules decide who may see and act on a review, and how the viewer capabilities report them.
status: draft
owners:
- media-platform
sources:
- id: reviews-access
  title: backend/src/reviews/domain/access.py
  resource: ../../../backend/src/reviews/domain/access.py
- id: reviews-capabilities
  title: backend/src/reviews/domain/capabilities.py
  resource: ../../../backend/src/reviews/domain/capabilities.py
- id: reviews-search-gateway
  title: backend/src/reviews/infra/search_gateway.py
  resource: ../../../backend/src/reviews/infra/search_gateway.py
- id: route-permissions
  title: backend/src/auth/custom_authorizer/route_permissions.py
  resource: ../../../backend/src/auth/custom_authorizer/route_permissions.py
- id: reviews-service-helpers
  title: backend/src/reviews/api/service.py
  resource: ../../../backend/src/reviews/api/service.py
---

# Reviews access rules

## Overview

Access has two layers. The API authorizer checks one permission per route. The handler then checks the
caller against the review: whether they are a participant, an acting assignee, the creator or the
asset owner. The viewer capabilities report the result of the second layer to the client.

## Rules and behaviour

### Permissions

| Permission | Allows |
|---|---|
| `reviews:create` | Creating a review and resubmitting one. |
| `reviews:list` | `GET /reviews`. |
| `reviews:read` | Reading a review, annotations, queues, filters, types, the directory, and commenting as a participant. |
| `reviews:update` | `PUT /reviews/{reviewId}`. |
| `reviews:delete` | Cancelling a review one did not create. |
| `reviews:decide` | Decisions, claims, release, skip, checklists, annotations and Next. |
| `reviews:assign` | Reassigning and moving a review. |
| `reviews:admin` | Seeing and acting on every review of the tenant, managing queues, members and types, and creating shared filters. |
| `reviews.identity:decide` | Deciding an identity review, on top of `reviews:decide`. |
| `reviews.identity:redact` | Erasure redaction. A service principal only. |

The edge map is `backend/src/auth/custom_authorizer/route_permissions.py`. Some routes map to
`reviews:read` at the edge and the handler narrows them: cancellation to the creator or
`reviews:delete`, comment edits to the author, and filter writes to the owner or an administrator.

### Participants

A participant is an assignee, a member of the review's queue, the creator, or a mentioned user.
`reviews:admin` counts as a participant of every review. A user is a queue member directly or
through a team in the `custom:teams` claim. A change to a team's roster applies when the user's
token is refreshed.

| Action | Rule |
|---|---|
| Read a review | A participant, or the effective owner of the asset with `reviews:read`. |
| Comment | A participant with `reviews:read`, or an administrator. |
| Annotate | An acting assignee, never the asset owner. |
| Decide | An acting assignee, never the asset owner, and never the creator unless an administrator. |
| Claim | A queue member or administrator with `reviews:decide`, who is neither the creator (unless administrator) nor the asset owner. The review must be unassigned, held by a lapsed claim, or already theirs. |
| Release | The holder of a live claim. |
| Skip | A current assignee with `reviews:decide`. |
| Reassign | The creator, an administrator, a current assignee or a queue member, with `reviews:assign`. Naming oneself needs creator or administrator rights. |
| Move | The creator, an administrator or a member of the current queue, with `reviews:assign`. |
| Cancel | The creator, or a holder of `reviews:delete`. |
| Update | The creator or an administrator. |
| Resubmit | The creator, the asset owner or an administrator, with `reviews:create`. |

An acting assignee is named on the review and holds `reviews:decide`. When the review is claimed,
only the holder of a live claim acts. An administrator acts on any review.

The effective owner of an asset is the assigned owner, else the uploader, else the folder owner.
The service reads these facts from the `assets` table.

### Visibility in lists

Search queries are built in a fixed order: the tenant term, the visibility clause, the criteria
of a queue or filter, then the request filters. The visibility clause lets a non-administrator see
reviews where they are an assignee, the requester or a mentioned user, or where the review is in one
of their queues. Administrators have no clause beyond the tenant term. `requestedBy` with another
user's id needs `reviews:admin`.

### Viewer capabilities

`GET /reviews/{reviewId}` returns a `viewer` block with `decide`, `annotate`, `skip`, `reassign`, `claim`
and `release`. Each is `{allowed, reason}`. The block uses the same predicates as the action
routes, so the client and the server agree. The routes stay authoritative, and a capability never
grants anything.

| Reason | Meaning |
|---|---|
| `review_closed` | The review is final. |
| `service_principal` | The caller is a service. |
| `no_permission` | The caller lacks the route's permission. |
| `asset_owner` | The caller owns the asset. |
| `requester` | The caller created the review. |
| `not_assigned` | The caller is not an acting assignee, or holds no claim. |
| `identity_permission` | The caller lacks `reviews.identity:decide`. |
| `claimed_by_other` | Someone else holds a live claim. |
| `not_member` | The caller is not a member of the queue. |
| `assigned` | The review has assignees, so it cannot be claimed. |

## Interfaces

The rules apply to every route in [API](api.md). The `viewer` block is part of the detail response.

## Errors

| Code | Status | Cause |
|---|---|---|
| `FORBIDDEN` | 403 | The caller lacks a permission or the object-level right. |
| `NOT_ASSIGNED` | 403 | The caller is not an acting assignee. |
| `SELF_REVIEW_FORBIDDEN` | 422 | The caller owns the asset or created the review and tried to decide it. |
| `REVIEW_NOT_FOUND` | 404 | The review does not exist in the tenant. |

## Related

- [Overview](overview.md)
- [Decisions](decisions.md)
- [Queues](queues.md)
- [Authentication and authorization](../../concepts/authentication-authorization.md)
