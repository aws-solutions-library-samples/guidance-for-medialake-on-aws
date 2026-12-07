---
type: Domain Reference
title: Reviews architecture
description: The components of the Reviews service, what triggers each worker, the stores it uses, and code-derived structural facts.
status: draft
owners:
- media-platform
resource_refs:
- stack:ReviewServiceStack
- domain-layer:domain-reviews
sources:
- id: reviews-stack
  title: infra/stacks/review_service_stack.py
  resource: ../../../infra/stacks/review_service_stack.py
- id: data-plane-stack
  title: infra/stacks/data_plane_stack.py
  resource: ../../../infra/stacks/data_plane_stack.py
- id: reviews-api-handler
  title: backend/src/reviews/api/handler.py
  resource: ../../../backend/src/reviews/api/handler.py
- id: reviews-workers
  title: backend/src/reviews/workers
  resource: ../../../backend/src/reviews/workers
provenance:
  extracted:
  - '41 HTTP route(s) parsed from @app.<verb>() decorators (verb+path).'
  - '20 event class(es) defined in domain/events.py; 3 class(es) confirmed emitted via a direct publish_event(Class(...)) call.'
  - 'Emission mechanisms detected: direct_publish_event_class, publish_event(variable).'
  - 'CDK detail_type patterns in the service stack: AgentHumanReviewNeeded, AssetMovedToTrash, AssetPermanentlyDeleted, ConsumedEvents.IDENTITY_PROPOSAL_APPLY_FAILED, ConsumedEvents.IDENTITY_PROPOSAL_CLOSED, ConsumedEvents.IDENTITY_PROPOSAL_OPENED.'
  - '3 worker directory/directories with handler.py.'
  inferred:
  - The components, triggers and stores of the Reviews service.
---

# Reviews architecture

## Components

```mermaid
flowchart LR
    client[API clients] --> gw[API Gateway]
    gw --> api[Reviews API function]
    api --> table[(reviews table)]
    api --> os[(reviews-0001 index)]
    api --> sched[EventBridge Scheduler]
    api --> sfn[Step Functions]
    api --> bus{{Event bus}}
    api --> assets[(assets table)]
    api --> ent[Entities API]
    sched --> sw[reviews-scheduled]
    sw --> table
    sw --> sfn
    sw --> bus
    bus -- asset deleted, agent review --> eq[[reviews-events queue]]
    eq --> ew[reviews-events]
    ew --> table
    ew --> sched
    ew --> sfn
    table -- stream --> iw[reviews-indexer]
    iw --> os
    iw --> table
```

The diagram shows the API function and the three workers, the table and index they share, and the
Scheduler and Step Functions calls that carry deadlines and pipeline callbacks.

The stack `ReviewServiceStack` deploys the API and the three workers. The `reviews` table, its stream
and the `reviews-0001` index category belong to the data plane stack. The stack finds shared resources
through SSM parameters and has no build-time dependency on another service stack.

## Workers

| Worker | Trigger | Purpose |
|---|---|---|
| `reviews-api` | API Gateway, resource path `reviews` | Serves every route under `/reviews`. Runs with the OpenSearch role for the reviews category. |
| `reviews-events` | The `reviews-events` queue (batch of 10, partial failures reported, visibility timeout 360 seconds, 5 receives before the dead-letter queue) | Cancels reviews of deleted assets and creates reviews for agents. |
| `reviews-scheduled` | EventBridge Scheduler, through a role that may invoke only this function | Applies a review's timeout and records its deadline breach. |
| `reviews-indexer` | The reviews table stream: batch of 25, from the oldest record, 3 retries, bisect on error, failures to a dead-letter queue | Writes the search document and closes the other assignment rows of a finished review. |

The stream mapping passes only `METADATA` rows on insert and modify, so child rows never reach the
indexer. The indexer also takes `{"action": "reindex"}` as a direct invocation. It indexes every review
in the table and closes assignment rows that remain open on finished reviews.

## Schedules

Each review has two one-shot schedules, a deadline schedule and a timeout schedule, named
`{prefix}-{environment}-reviews-{kind}-{reviewId}`. They target `reviews-scheduled` and delete themselves
after they fire. The API, the events worker and the scheduled worker may create, update, get and delete
schedules whose names start with the stem. The API and the events worker may pass the target role.

## Stores

| Store | Content | Access |
|---|---|---|
| `reviews` table | Reviews, rows, types, queues, filters, idempotency records. See [data model](data-model.md). | Read and write for all four functions. |
| `reviews-0001` index | One document per review. | The API reads. The indexer writes. |
| `assets` table | The asset owner facts. | `GetItem` by the API. The events worker holds the grant and does not use it. |
| Runtime resource registry | One entry per schedule, for teardown. | Written when a schedule is created and removed when it is deleted. |

## IAM

- The API, the scheduled worker and the events worker may call `states:SendTaskSuccess`,
  `states:SendTaskFailure` and `states:SendTaskHeartbeat`. No Reviews code sends a heartbeat. The resource is `*`, because these actions
  take no resource.
- All four functions may publish to the application event bus and use the platform key for the table.
- The stack grants the API `execute-api:Invoke` on two Entities routes only: `POST`
  `/v1/entities/match-exclusions` and `DELETE` `/v1/entities/match-exclusions/{id}/{id}`. The code
  never calls the `DELETE` route. The merge call to `/entities/{loser}/merge` has no grant in this
  stack. The stack also grants the user and team list routes for the directory.

## Related

- [Overview](overview.md)
- [Events](events.md)
- [API](api.md)
- [Lifecycle](lifecycle.md)

---

Every section from here to the end of the page is derived from the code by
`tools/knowledge/refresh_structural_facts.py` and is not edited by hand.

## Structural facts

<!-- generated:facts:begin -->
## HTTP API (41 routes, verified from decorators)

- **GET** (12): `/reviews`, `/reviews/<review_id>`, `/reviews/<review_id>/annotations`, `/reviews/<review_id>/annotations/<annotation_id>/comments`, `/reviews/directory`, `/reviews/filters`, `/reviews/filters/<filter_id>/reviews`, `/reviews/queues`, `/reviews/queues/<queue_id>`, `/reviews/queues/<queue_id>/members`, `/reviews/queues/<queue_id>/reviews`, `/reviews/types`
- **POST** (15): `/reviews`, `/reviews/<review_id>/annotations`, `/reviews/<review_id>/annotations/<annotation_id>/comments`, `/reviews/<review_id>/claim`, `/reviews/<review_id>/decision`, `/reviews/<review_id>/move`, `/reviews/<review_id>/reassign`, `/reviews/<review_id>/release`, `/reviews/<review_id>/resubmit`, `/reviews/<review_id>/skip`, `/reviews/filters`, `/reviews/identity/redact`, `/reviews/queues`, `/reviews/queues/<queue_id>/next`, `/reviews/types`
- **PUT** (8): `/reviews/<review_id>`, `/reviews/<review_id>/annotations/<annotation_id>`, `/reviews/<review_id>/annotations/<annotation_id>/comments/<comment_id>`, `/reviews/<review_id>/checklist`, `/reviews/filters/<filter_id>`, `/reviews/queues/<queue_id>`, `/reviews/queues/<queue_id>/members`, `/reviews/types/<type_id>`
- **DELETE** (6): `/reviews/<review_id>`, `/reviews/<review_id>/annotations/<annotation_id>`, `/reviews/<review_id>/annotations/<annotation_id>/comments/<comment_id>`, `/reviews/filters/<filter_id>`, `/reviews/queues/<queue_id>`, `/reviews/types/<type_id>`

## Events

Defined in `domain/events.py` (20): `ReviewCreated`, `ReviewUpdated`, `ReviewCancelled`, `ReviewAssigned`, `ReviewReassigned`, `ReviewDecisionSubmitted`, `ReviewSubjectDecided`, `ReviewChangesRequested`, `ReviewResubmitted`, `AnnotationCreated`, `CommentCreated`, `ReviewSlaBreached`, `ReviewAssetDeleted`, `ReviewTypeUpdated`, `ReviewQueued`, `ReviewClaimed`, `ReviewReleased`, `ReviewMoved`, `ReviewQueueUpdated`, `ReviewFilterUpdated`.

Confirmed emitted via direct `publish_event(Class(...))` (3): `ReviewAssetDeleted`, `ReviewCancelled`, `ReviewSlaBreached`.

Also emitted via factory/helper call(s): `decision_submitted_event()`, `review_created_event()`.

> Emission also uses indirection (publish_event(variable)), so the confirmed-direct list is a **lower bound**; the full emitted set was not exhaustively traced.

## Consumed events (registry)

`contracts/consumers.json` registers this domain as consuming: `agent-human-review-needed`, `identity-proposal-apply-failed`, `identity-proposal-closed`, `identity-proposal-opened`. Corroborate with the domain CDK rule before treating as live.

## CDK EventBridge detail-type patterns

`AgentHumanReviewNeeded`, `AssetMovedToTrash`, `AssetPermanentlyDeleted`, `ConsumedEvents.IDENTITY_PROPOSAL_APPLY_FAILED`, `ConsumedEvents.IDENTITY_PROPOSAL_CLOSED`, `ConsumedEvents.IDENTITY_PROPOSAL_OPENED`

Literal/symbolic patterns from the service stack; symbolic constants are not rewritten as guessed wire values.

## Worker directories with handler.py (3)

`reviews_events`, `reviews_indexer`, `reviews_scheduled`

Trigger type (queue/stream/schedule/rule) is not inferred from the name; check the CDK event source.

## Python domain modules (10)

`access`, `capabilities`, `errors`, `events`, `identity`, `models`, `services`, `state_machine`, `system_queues`, `system_types`

## shared_utilities imports (AST)

`(root)`, `api_helpers`, `config_utils`, `directory`, `events`, `exceptions`, `health_route`, `models`, `pagination`, `refs`, `request_context`, `runtime_registry`, `service_signing`, `tenant_keys`, `time_utils`
<!-- generated:facts:end -->
