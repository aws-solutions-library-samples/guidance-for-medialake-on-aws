---
type: Domain Topic
title: Identity reviews
description: How identity naming and merge reviews carry typed payloads, which outcomes a reviewer may choose, which writes the service makes in the Entities service, and how erasure redacts review evidence.
status: draft
owners:
- media-platform
sources:
- id: reviews-identity-domain
  title: backend/src/reviews/domain/identity.py
  resource: ../../../backend/src/reviews/domain/identity.py
- id: reviews-identity-routes
  title: backend/src/reviews/api/routes/identity.py
  resource: ../../../backend/src/reviews/api/routes/identity.py
- id: reviews-entities-client
  title: backend/src/reviews/infra/entities_client.py
  resource: ../../../backend/src/reviews/infra/entities_client.py
- id: reviews-decision-routes
  title: backend/src/reviews/api/routes/decisions.py
  resource: ../../../backend/src/reviews/api/routes/decisions.py
- id: reviews-repositories
  title: backend/src/reviews/infra/repositories.py
  resource: ../../../backend/src/reviews/infra/repositories.py
- id: reviews-stack
  title: infra/stacks/review_service_stack.py
  resource: ../../../infra/stacks/review_service_stack.py
- id: api-stack
  title: infra/stacks/api_stack.py
  resource: ../../../infra/stacks/api_stack.py
---

# Identity reviews

## Overview

An identity review asks a person to name someone found in media, or to decide whether two identities
are the same. It uses the same queues, claims and deadlines as any review. Its `purpose` selects a typed
payload, and its decision carries a structured `identityDecision` next to the verb.

## Rules and behaviour

### Purposes and payloads

| Purpose | Payload | Mode |
|---|---|---|
| `generic` | none | `single` |
| `identity.naming` | `identityNaming`: one candidate cluster | `single` |
| `identity.merge` | `identityMerge`: two identities side by side | `comparison` by default |

A request supplies at most one payload and it must match the purpose. The payload is a copy of the
candidate record. Its crops must already be published, because a review can wait for weeks.

- **Naming payload.** A `candidateRef` (run and cluster), the asset id, up to 24 subject occurrences
  (track, start and end in milliseconds, crop keys, frame time, region, quality rank), a celebrity vote
  (name, score, datapoints), up to 5 ranked matches (entity, similarity, face model version, a
  `suppressed` mark and reason), and an optional prefill (source, name, entity, kind, confidence).
- **Merge payload.** Two different entity ids, evidence for each side (occurrences, crop keys,
  similarity, face model version) and the proposer (kind, actor, run, rationale).

The response returns both payloads with camelCase keys.

### Decisions

An identity review needs `identityDecision` in the decision request, and a generic review refuses it.
The `decision` verb must match the kind.

| Kind | Verb | Fields | Allowed on |
|---|---|---|---|
| `name` | `approve` | `target`: an existing `entityId`, or a new `name` with `identityKind` | naming |
| `merge_into` | `approve` | `mergeTargetEntityId`, the surviving identity | naming, merge |
| `reject_not_person` | `reject` | optional `negativeConstraint` | naming, merge |
| `defer` | `request_changes` | `defer`: `reason` and `revisitAfter` | naming, merge |

A `target` names an existing identity or creates a new one, never both. A new identity needs an
`identityKind` of `unknown_recurring_identity`, `human_person`, `fictional_character` or
`animated_character`. A field that belongs to another kind is refused.

### Outcomes

- **Name, merge or reject on a naming review.** The review finishes through the normal decision
  transaction. The callback carries `purpose` and `identityDecision`, and the pipeline applies naming,
  merging and face attachment under its own identity.
- **Keep distinct.** A `reject_not_person` on a merge review records a keep-distinct constraint between
  the two identities under review in the Entities service, before the review is decided. An explicit
  `negativeConstraint` on the decision names another pair instead, with a scope (`asset`, `production`
  or `tenant`) and an expiry. The Entities service applies its own defaults when none is given. The
  decision of a naming review records no constraint unless it names one.
- **Merge without a pipeline.** A `merge_into` on a merge review that has no task token calls the Entities
  service to merge the loser into the survivor. The Reviews stack grants no `execute-api:Invoke` on
  the merge route, so the call needs a grant that comes from elsewhere. Without one, the decision may
  answer `REVIEW_MERGE_FAILED`. The survivor must be one of the two identities. A review
  with a task token leaves the merge to its pipeline.
- **Failures.** If the Entities call fails, the review stays undecided and the route answers `503` with
  `REVIEW_CONSTRAINT_WRITE_FAILED` or `REVIEW_MERGE_FAILED`. The reviewer repeats the same decision with
  the same `Idempotency-Key`.
- **Deferral.** A `defer` writes the decision record and stamps the review with `identity_deferred_until`,
  `identity_deferred_reason` and `identity_deferred_by`. The review does not change status, keeps its
  assignment rows and stays in its queue. A pipeline stays paused. `revisitAfter` must be a future
  instant with a time zone. Next skips the review for the deferring user until that time. When the review
  has no task token and its timeout is earlier than `revisitAfter` plus its deadline window, the
  deadline moves to that point and the overdue flag clears.

The Entities calls are signed requests from the `reviews-service` identity. That identity holds the
capabilities `entities.match-exclusions:create`, `entities.match-exclusions:remove` and
`entities:transition`.

### Erasure redaction

`POST /reviews/identity/redact` clears one identity's evidence from the identity reviews of one asset.
Only a service principal may call it, with `reviews.identity:redact`. The body has `assetId`,
`entityId` and `erasureId`, all required.

- A naming review is redacted when the erased identity is one of its ranked matches or its prefill
  target. Its occurrences, ranked matches, celebrity vote and prefill are cleared.
- A merge review is redacted when either side is the erased identity. Its evidence is cleared and
  the erased side's id is replaced by a marker.
- The decision, the actor and the timestamps stay. The write records `erasureId`, the entity and the
  time in `identity_redactions`.
- A redacted review that is not final is cancelled. A cancel that loses a race with a decision does
  not fail the call.
- A review with no data about the identity is left alone. A second call finds nothing and reports
  zero.
- The response has `reviewsRedacted`, `reviewsCancelled` and `reviewIds`.

## Interfaces

| Route | Permission | Notes |
|---|---|---|
| `POST /reviews` | `reviews:create` | A purpose other than `generic` needs `entities:update` for a user. |
| `POST /reviews/{reviewId}/decision` | `reviews:decide` | An identity review also needs `reviews.identity:decide`. |
| `POST /reviews/identity/redact` | `reviews.identity:redact` | Service principals only. |

## Errors

| Code | Status | Cause |
|---|---|---|
| `VALIDATION_ERROR` | 422 | A missing or misplaced `identityDecision`, a kind that does not fit the purpose, an invalid payload, a merge survivor that is not under review. |
| `INVALID_DECISION` | 422 | The verb does not match the kind. |
| `FORBIDDEN` | 403 | The caller lacks `reviews.identity:decide`, or a user called the redaction route. |
| `REVIEW_CONSTRAINT_WRITE_FAILED` | 503 | The keep-distinct write failed. |
| `REVIEW_MERGE_FAILED` | 503 | The merge failed. |

## Limits

| Limit | Value |
|---|---|
| Occurrences per identity review | 24 |
| Ranked matches per identity review | 5 |

## Related

- [Overview](overview.md)
- [Decisions](decisions.md)
- [Access](access.md)
- [Entities](../entities/overview.md)
