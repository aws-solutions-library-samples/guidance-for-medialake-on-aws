---
type: Domain Overview
id: domain-reviews
title: Reviews
description: The Reviews service routes human review work through queues, claims, decisions, annotations and deadlines, and reports each outcome to the pipeline or agent that asked for it.
status: draft
owners:
- media-platform
resource_refs:
- stack:ReviewServiceStack
- domain-layer:domain-reviews
sources:
- id: backend-src-reviews
  title: backend/src/reviews
  resource: ../../../backend/src/reviews
- id: reviews-stack
  title: infra/stacks/review_service_stack.py
  resource: ../../../infra/stacks/review_service_stack.py
- id: route-permissions
  title: backend/src/auth/custom_authorizer/route_permissions.py
  resource: ../../../backend/src/auth/custom_authorizer/route_permissions.py
- id: reviews-models
  title: backend/src/reviews/domain/models.py
  resource: ../../../backend/src/reviews/domain/models.py
- id: reviews-services
  title: backend/src/reviews/domain/services.py
  resource: ../../../backend/src/reviews/domain/services.py
- id: reviews-state-machine
  title: backend/src/reviews/domain/state_machine.py
  resource: ../../../backend/src/reviews/domain/state_machine.py
- id: deploy-limits
  title: infra/config/limits.py
  resource: ../../../infra/config/limits.py
---

# Reviews

## Purpose

The Reviews service holds the work that needs a person's judgement. A review asks one or more
people to approve, reject or comment on an asset, or on named segments of it, before a pipeline
continues or an agent proceeds. The service decides who may see and act on each review, tracks
its deadline, records every decision, and hands the outcome back to whatever asked for it.

## Responsibilities

The service owns:

- review creation from users, pipeline nodes and agents, through one creation sequence;
- review types, which set a deadline, allowed decisions, a checklist and a default queue;
- queues, their members, exclusive expiring claims, and the Next action;
- assignment, reassignment and moving a review between queues;
- decisions on a whole review or on each segment, with idempotent replay;
- annotations and threaded comments, checklists and change requests;
- saved filters over reviews;
- deadlines: an overdue flag, a staffing flag and a timeout action per review;
- identity reviews, which name a person or decide whether two identities are one;
- the search projection of reviews and the people directory used by review screens;
- resuming a paused pipeline with the outcome (task-token custody).

It does not own:

| Concern | Owner |
|---|---|
| Assets, their segments and their owners | [Assets](../assets/overview.md) |
| Running the pipeline that waits for a review | [Pipelines](../pipelines/overview.md) |
| People, teams and permissions | [Users](../users/overview.md), [Teams](../teams/overview.md), [Permissions](../permissions/overview.md) |
| Creating, merging and constraining entities | [Entities](../entities/overview.md) |
| Notifying people of review events | [Notifications](../notifications/overview.md) |

## Key concepts

| Term | Meaning |
|---|---|
| Review | One request for judgement about one asset, stored as a single item with child rows. |
| Review type | A tenant-level template: default deadline in hours, default priority, allowed decisions, checklist, revision limit and default queue. |
| Queue | The place a review's work lives. Every review is in exactly one queue. |
| Member | A user or team that sees a queue and may claim its reviews. |
| Assignee | A user named on a review. A queue member who claims a review becomes its only assignee for the lease. |
| Claim | An exclusive lease on a review, held by one user until `claim_expires_at`. |
| Subject | A segment of the asset that a review asks about. A review with subjects is segmented. |
| Decision | `approve`, `reject` or `request_changes`, recorded as an immutable item. |
| Revision cycle | A counter that rises each time a review is resubmitted after changes were requested. |
| Purpose | `generic`, `identity.naming` or `identity.merge`. An identity purpose carries a typed payload. |
| Filter | A saved search over reviews, private or shared. |
| Viewer capabilities | The `viewer` block of a review detail response, which says what the caller may do and why not. |

## Architecture

```mermaid
flowchart LR
    users[Reviewers and requesters] --> api[Reviews API]
    nodes[Pipeline nodes] --> api
    agentbus{{Event bus}} -- AgentHumanReviewNeeded --> evq[[Events queue]]
    assetbus{{Event bus}} -- asset deleted --> evq
    evq --> evw[Events worker]
    api --> table[(Reviews table)]
    evw --> table
    table -- stream --> idx[Indexer]
    idx --> os[(Reviews index)]
    api --> os
    api --> sch[Scheduler]
    sch --> sw[Scheduled worker]
    sw --> table
    api -- task token --> sfn[Step Functions]
    sw --> sfn
    evw --> sfn
    api --> bus{{Event bus}}
```

The diagram shows the API and three workers around one table, the search index built from the
table's stream, and the two ways a paused pipeline is resumed: a decision through the API, and a
timeout or asset deletion through a worker.

One Lambda function serves every route under `/reviews`. Three workers handle the stream, the
events queue and the schedules. [Architecture](architecture.md) lists the triggers and stores.

## Data model

All records live in one DynamoDB table, keyed by tenant. A review is one `METADATA` item with
child rows for assignments, subjects, decisions, annotations, change requests and idempotency
records. Comments live in their annotation's partition. Review types, queues, queue members and
filters live in per-tenant collection partitions. Two global secondary indexes serve assignee
and queue reads, and asset reads. See [data model](data-model.md) for keys and indexes.

```mermaid
erDiagram
    REVIEW ||--o{ ASSIGNMENT : "has"
    REVIEW ||--o{ SUBJECT : "asks about"
    REVIEW ||--o{ DECISION : "records"
    REVIEW ||--o{ ANNOTATION : "carries"
    REVIEW ||--o{ CHANGE_REQUEST : "raises"
    REVIEW ||--o{ IDEMPOTENCY : "guards"
    ANNOTATION ||--o{ COMMENT : "threads"
    REVIEW_TYPE ||--o{ REVIEW : "templates"
    QUEUE ||--o{ REVIEW : "holds"
    QUEUE ||--o{ QUEUE_MEMBER : "admits"
    REVIEW {
        string review_id
        string status
        string queue_id
        string type_id
        string purpose
        int version
        int revision_cycle
        string due_at
        string timeout_at
    }
    ASSIGNMENT {
        string assignee_id
        string assignee_type
        string row_state
    }
    SUBJECT {
        string subject_key
        string decision
    }
    DECISION {
        string decided_by
        string verb
        int revision_cycle
    }
    ANNOTATION {
        string annotation_id
        string comment_type
        string status
        int revision_cycle
    }
    COMMENT {
        string comment_id
        string parent_comment_id
        int depth
    }
    CHANGE_REQUEST {
        string change_request_id
        string status
    }
    IDEMPOTENCY {
        string idempotency_key
        string request_hash
        int ttl
    }
    REVIEW_TYPE {
        string type_id
        float default_sla_hours
    }
    QUEUE {
        string queue_id
        int claim_lease_minutes
        int version
    }
    QUEUE_MEMBER {
        string member_id
        string kind
    }
```

The diagram shows the records of the service and how they relate. Filters are stored in their own
partition and relate to no other record.

## Interfaces

| Interface | Reference |
|---|---|
| HTTP API, `/reviews` | [API](api.md) |
| Events published and consumed | [Events](events.md) |
| Review lifecycle, deadlines and cancellation | [Lifecycle](lifecycle.md) |
| Queues, members, claims, Next and filters | [Queues](queues.md) |
| Decisions, checklists and change requests | [Decisions](decisions.md) |
| Annotations and comments | [Annotations](annotations.md) |
| Identity reviews and erasure redaction | [Identity reviews](identity.md) |
| Who may see and do what | [Access](access.md) |

The route groups are reviews, review types, queues, saved filters, annotations and comments, the
people directory, and identity redaction. The deep health route is `GET` `/reviews/health`. It
checks the reviews table and the reviews search index and needs `platform.observability:read`.

The service's permissions are `reviews:create`, `reviews:list`, `reviews:read`, `reviews:update`,
`reviews:delete`, `reviews:decide`, `reviews:assign` and `reviews:admin`. Two more apply to
identity reviews: `reviews.identity:decide` and `reviews.identity:redact`. The route-to-permission
map is `backend/src/auth/custom_authorizer/route_permissions.py`. [Access](access.md) lists the
checks that the handlers add on top of it.

## Configuration

| Setting | Where | Effect |
|---|---|---|
| `deployment.max_review_subjects` | Deployment configuration, default 500, range 1 to 5,000 | Subjects one review may carry. Set as `MAX_REVIEW_SUBJECTS` on every Reviews function. |
| `claim_lease_minutes` | Per queue, default 30, range 5 to 480 | Length of a claim. |
| `overdue_grace_hours` | Per request, queue or review type, default 24, range 0 to 720 | Time between a review becoming overdue and its timeout action. |
| `default_sla_hours` | Per review type, default 24, up to 8,760 | Base deadline of a review. |
| `max_revision_cycles` | Per review type, default 10, range 1 to 100 | Resubmissions allowed. |

Environment variables set by the stack differ per function. `EVENT_BUS_NAME` comes from the Lambda
factory, and nothing is published without it. `REVIEWS_TABLE_NAME`, `REVIEWS_INDEX`,
`RESOURCE_PREFIX` and `ENVIRONMENT` are common. `OPENSEARCH_ENDPOINT` and `OPENSEARCH_REGION` go to
the API and the indexer. `ASSET_TABLE_NAME` goes to the API and the events worker.
`REVIEWS_SCHEDULER_ROLE_ARN`, `REVIEWS_SCHEDULED_TARGET_ARN`, `ENTITIES_API_URL` and
`PLATFORM_API_BASE_URL` go to the API function only.

## Dependencies

| Calls | For |
|---|---|
| Assets table | `GetItem` for the asset owner, to prevent self-review and to allow an owner to resubmit. |
| Entities API | Recording keep-distinct constraints, and applying a merge a reviewer chose. See [identity reviews](identity.md). |
| Users and Teams APIs | The people directory behind `GET /reviews/directory`, read on the `reviews-service` identity. |
| OpenSearch | The reviews index: lists, counts and summaries. |
| EventBridge Scheduler | One timeout schedule and one deadline schedule per review. |
| Step Functions | `SendTaskSuccess` and `SendTaskFailure` to resume a paused pipeline. |
| EventBridge | Publishing review events and consuming asset and agent events. |

| Called by | For |
|---|---|
| The web application | Every user-facing review operation. |
| `human-review` and `identity-review` nodes | Creating reviews with a task token. See [pipelines](../pipelines/overview.md). |
| Agents | `AgentHumanReviewNeeded` events that open reviews. |
| The identity erasure worker | `POST /reviews/identity/redact`. |
| [Assets](../assets/overview.md) | Consumes `ReviewDecisionSubmitted` to promote held segment lanes. |

## Security and tenancy

- Every key starts with the tenant, and the tenant comes from the caller's context. An id that
  contains `#` is refused in every key.
- A caller sees a review when they are an assignee, a member of its queue (directly or through a
  team in the `custom:teams` claim), its creator or a mentioned user. `reviews:admin` sees all
  reviews of the tenant.
- The asset owner never decides, annotates or claims a review of their own asset. A review's
  creator cannot decide it unless they hold `reviews:admin`.
- Search queries always carry the tenant term and the visibility clause. A queue the caller may
  not see answers `404`, so its existence is not disclosed.
- A pipeline task token is stored on the review item and never appears in a response, an event or
  a log line.
- The fields `workflowExecutionId`, `stepToken`, `pipelineId`, `agentId` and `agentExecutionId` may
  be set only by a service principal.
- Review data is encrypted with the platform's customer-managed key. See
  [tenancy](../../concepts/tenancy.md).

## Limits

| Limit | Value |
|---|---|
| Subjects per review | 500 by default (`deployment.max_review_subjects`) |
| Assignees per review | 50 |
| Annotations per review | 1,000 |
| Comments per annotation | 100 |
| Comment nesting depth | 3 |
| Checklist items per type or request | 50 |
| Queues per tenant | 100 |
| Users per queue | 100 |
| Teams per queue | 50 |
| Saved filters per owner | 100 |
| Mentions per comment | 50 |
| Title, queue name and filter name length | 255 characters |
| Notes and reasons | 16,000 characters |
| Annotation and comment bodies | 32,000 characters |
| Instructions | 64,000 characters |
| Occurrences per identity review | 24 |
| Ranked matches per identity review | 5 |
| Page size | 20 by default, 100 at most |

## Operations

- A dead-letter queue with a depth alarm backs the events queue and the table stream mapping.
- An alarm fires when the account's EventBridge Scheduler schedule count passes 8,000,000.
- The indexer accepts an on-demand `{"action": "reindex"}` invocation. It rebuilds the index from
  a table scan and closes assignment rows that remain open on finished reviews. See
  [architecture](architecture.md).
- Schedule names are `{prefix}-{environment}-reviews-{kind}-{reviewId}`, shortened with a digest
  when they exceed 64 characters. Each schedule is also recorded in the runtime resource registry,
  so teardown finds it.
- Replaying a decision with the same `Idempotency-Key` re-sends a task callback that was not
  delivered. See [decisions](decisions.md).

## Related

- [Lifecycle](lifecycle.md)
- [Queues](queues.md)
- [Decisions](decisions.md)
- [Annotations](annotations.md)
- [Identity reviews](identity.md)
- [Access](access.md)
- [Data model](data-model.md)
- [Events](events.md)
- [Architecture](architecture.md)
- [API](api.md)
- [Persistence and projection planes](../../concepts/persistence-projection-planes.md)
- [Tenancy](../../concepts/tenancy.md)
