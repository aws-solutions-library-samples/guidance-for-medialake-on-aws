---
type: Domain Overview
id: domain-platform-ops
title: Platform Ops
description: The Platform Ops service shows operators the health of every service, keeps every dead-lettered message in an inbox they can replay or discard, reports cost and its drift from the AWS bill, and offers guarded consoles for OpenSearch, Neptune and S3 Vectors.
status: draft
owners:
- media-platform
resource_refs:
- stack:PlatformConsoleServiceStack
- domain-layer:domain-platform_ops
sources:
- id: backend-src-platform-ops
  title: backend/src/platform_ops
  resource: ../../../backend/src/platform_ops
- id: platform-ops-handler
  title: backend/src/platform_ops/api/handler.py
  resource: ../../../backend/src/platform_ops/api/handler.py
- id: platform-ops-auth
  title: backend/src/platform_ops/api/auth.py
  resource: ../../../backend/src/platform_ops/api/auth.py
- id: platform-console-stack
  title: infra/stacks/platform_console_service_stack.py
  resource: ../../../infra/stacks/platform_console_service_stack.py
- id: dlq-escalator-construct
  title: infra/constructs/domain/dlq_escalator.py
  resource: ../../../infra/constructs/domain/dlq_escalator.py
- id: managed-queue-construct
  title: infra/constructs/core/managed_queue.py
  resource: ../../../infra/constructs/core/managed_queue.py
- id: dlq-events-table
  title: infra/constructs/data/platform_dlq_events_table.py
  resource: ../../../infra/constructs/data/platform_dlq_events_table.py
- id: observability-constants
  title: infra/constants/_services/observability.py
  resource: ../../../infra/constants/_services/observability.py
- id: platform-constants
  title: infra/constants/_services/platform.py
  resource: ../../../infra/constants/_services/platform.py
- id: route-permissions
  title: backend/src/auth/custom_authorizer/route_permissions.py
  resource: ../../../backend/src/auth/custom_authorizer/route_permissions.py
---

# Platform Ops

## Purpose

The Platform Ops service is the operators' view of a Media Lake deployment. It answers these
questions: which services are healthy and since when, which dead-lettered messages need a
decision, whether the cost figures match the AWS bill, and what the data stores hold. It serves
the `/platform` API, runs the single consumer of every dead-letter queue, and runs the scheduled
cost reconciler.

The service acts on the platform plane. It spans tenants, and only callers who hold an explicit
`platform.*` permission can use it.

## Responsibilities

The service owns:

- the health of every domain, derived from CloudWatch on request and shown as a band timeline,
  a current summary, per-domain detail and a per-service drill-down;
- deploy and alarm markers for the timeline;
- the queue inventory with live depth and oldest-message age;
- operator-triggered self-tests that call a domain's own health route;
- the failed-message store, the escalator that fills it, and the inbox that replays or discards
  its items;
- cross-domain cost reads and the reconciliation of computed spend against the AWS bill;
- the OpenSearch, Neptune and S3 Vectors consoles, and the audit event for each console command.

It does not own:

| Concern | Owner |
|---|---|
| Creating a queue, its dead-letter queue and its tags | The `ManagedQueue` construct in `infra/constructs/core/managed_queue.py` |
| Writing cost facts | The domains that publish them, such as [Models](../models/overview.md) |
| Storing and searching audit records | [Audit](../audit/overview.md) |
| Each domain's own health route | The domain; see [Architecture](architecture.md) |
| Queue depth gauges on the storage-connector screens | [Connectors](../connectors/overview.md) |

## Key concepts

| Term | Meaning |
|---|---|
| Plane | A group of routes behind one permission family. The observability plane uses `platform.observability`. The console plane uses `platform.console`. |
| Band | A health verdict: `healthy`, `unknown`, `degraded` or `error`. A bucket with no data is `unknown`, never `healthy`. |
| Window | The time span of a health read: `1h`, `6h`, `24h`, `7d`, `30d`, or a custom range. |
| Bucket | One time slice of a window. Its width is the period. |
| Managed queue | An SQS queue created with the `ManagedQueue` construct and tagged `medialake:managed-queue`. |
| Failed message | An item in the failed-message store: one dead-lettered message, keyed by what failed. |
| Escalation | Copying a dead-lettered message into the failed-message store. |
| Failure group | All failed messages with the same domain and error code. |
| Replay | Sending a stored message back to the queue it came from. |
| Discard | Closing a failed message without recovering it, with a recorded reason. |
| Preset tool | A fixed, read-only diagnostic of a console service. |
| Reconciliation | Comparing the computed spend of one settled window with the AWS bill. |
| Drift | The signed difference between computed spend and billed spend. |

## Architecture

```mermaid
flowchart LR
    ops[Operators] --> gw[API Gateway]
    gw --> api[Platform API function]
    api --> cw[(CloudWatch, SQS, CloudFormation)]
    api --> snap[(Health snapshot table)]
    api --> store[(Failed-message store)]
    api --> athena[(Athena cold tier)]
    api --> consoles[(OpenSearch, Neptune, S3 Vectors)]
    api --> bus{{Event bus}}
    dlqs[Dead-letter queues] --> esc[DLQ escalator]
    esc --> store
    esc --> bus
    api -- replay --> queues[Source queues]
    sched[Schedule] --> rec[Cost reconciler]
    rec --> athena
    rec --> cw
```

The diagram shows the functions of the service, the stores and AWS services each one
reads, and the event bus that carries the service's events.

`PlatformConsoleServiceStack` deploys the Platform API function, which serves every route under
`/platform`, and the cost reconciler. `DlqEscalator` deploys the escalator in the data plane
stack. See [architecture](architecture.md).

| Topic | Page |
|---|---|
| Health timeline, windows, markers, queues, self-tests | [Health observability](health.md) |
| Escalation of dead-lettered messages | [DLQ escalation](dlq-escalation.md) |
| The failed-message inbox: replay and discard | [DLQ inbox](dlq-inbox.md) |
| Cost reads and reconciliation | [Cost](cost.md) |
| The OpenSearch, Neptune and S3 Vectors consoles | [Service consoles](service-console.md) |

## Data model

The service stores records in the DynamoDB tables below.

```mermaid
erDiagram
    DLQ_EVENT {
        string partition_key PK "TENANT#id or PLATFORM"
        string sort_key "DLQEVENT#domain#failureClass#hash"
        string status
        string domain
        string error_code
        string severity
        string original_message
        number attempt_count
        number ttl
    }
    HEALTH_SNAPSHOT {
        string partition_key PK "SNAPSHOT"
        string sort_key "kind#window"
        string payload
        number computed_at
        number lease_until
        number ttl
    }
```

The diagram shows the two tables. The failed-message store holds one item per distinct failure.
The health snapshot table holds one compressed payload per snapshot kind and window.

The failed-message store (`platform-dlq-events`) has these global secondary indexes: `GSI1`
(status, across tenants), `GSI2` (domain) and `GSI3` (failure group). Its time-to-live is 90
days from the first write of an item. See [DLQ escalation](dlq-escalation.md) for the keys and
[DLQ inbox](dlq-inbox.md) for the states. The snapshot table (`platform-health-snapshots`) has
no secondary index and keeps an entry for one hour. See [Health observability](health.md).

The cost reconciler and the console routes store nothing. The reconciler publishes metrics and a
log line only.

## Interfaces

| Interface | Reference |
|---|---|
| HTTP API, `/platform` | [API](api.md) |
| Events | [Events](events.md) |
| Permissions | `backend/src/auth/custom_authorizer/route_permissions.py` |

Every route needs a `platform.*` permission. The edge checks the permission named in the route
table, and the handler checks it again as described under Security and tenancy.

| Route group | Permission |
|---|---|
| Health, markers, metrics, queues, service detail, self-tests | `platform.observability:read` |
| Failed-message reads | `platform.observability:read` |
| Replay of one message or a group | `platform.observability:replay` |
| Discard of one message or a group | `platform.observability:discard` |
| Cost reads | `platform.observability:read` |
| Start a reconciliation | `platform.console:execute` |
| Console health, tool lists, index reads | `platform.console:read` |
| Console tools and queries | `platform.console:execute` |

Failures use the shared error classes: `ValidationError` answers `400`, `ForbiddenError` `403`,
`NotFoundError` `404` and `ConflictError` `409`. The cost routes also answer with these codes.

| Code | Status | Meaning |
|---|---|---|
| `COST_STORE_UNAVAILABLE` | 503 | The cost query could not run: no publisher, no workgroup, an Athena failure or a timeout. |
| `RECONCILER_NOT_CONFIGURED` | 503 | The deployment has no reconciler function name. |
| `RECONCILER_START_FAILED` | 502 | The reconciler invocation was refused. |

## Configuration

The Platform API function reads these environment variables, which the stack sets.

| Variable | Meaning |
|---|---|
| `DLQ_EVENTS_TABLE` | The failed-message store. Required by the inbox routes. Optional for the health routes. |
| `HEALTH_SNAPSHOT_TABLE` | The snapshot table. When unset, every read composes live. |
| `OBSERVABILITY_DOMAINS` | Comma-separated domain names that always get a timeline row. |
| `OBSERVABILITY_EXCLUDED_DOMAINS` | Domains that never get a row. The stack sets `build`. |
| `OBSERVABILITY_DOMAIN_API_PATHS` | `domain=path` pairs for domains whose REST path differs from their name. |
| `RESOURCE_PREFIX`, `ENVIRONMENT` | Select the `{prefix}-{env}-` name prefix that ignores other deployments. |
| `REST_API_NAME` | The REST API whose edge metrics the service charts. |
| `API_BASE_URL` | Base URL for self-tests. |
| `OPENSEARCH_ENDPOINT`, `OPENSEARCH_REGION` | The OpenSearch console target. |
| `NEPTUNE_ENDPOINT`, `NEPTUNE_PORT` | The Neptune console target. The port defaults to `8182`. |
| `S3_VECTOR_BUCKET_NAME` | The one vector bucket the S3 Vectors console addresses. |
| `PLATFORM_CONSOLE_ALLOW_MUTATIONS` | `true` allows mutating console queries. The stack sets `false`. |
| `COST_CATALOG`, `COST_DATABASES`, `COST_TABLE`, `COST_WORKGROUP` | The Athena sources of the cost reads. |
| `COST_METRIC_NAMESPACE`, `COST_RECONCILER_SERVICE`, `COST_RECONCILER_FUNCTION` | Where the API reads the reconciler verdict, and which function a manual run invokes. |

The deployment sets the reconciler's policy in `PlatformCost` (`infra/constants/_services/platform.py`).
See [Cost](cost.md). The escalator takes one variable, `DLQ_EVENTS_TABLE`. Queue behaviour comes
from queue tags and from `PlatformObservability` in `infra/constants/_services/observability.py`.

## Dependencies

| Dependency | Use |
|---|---|
| CloudWatch | Lambda, queue and API metrics; alarm history; the reconciler's metrics. |
| Resource Groups Tagging API | Discovery of managed queues, tagged functions and tagged alarms. |
| SQS | Live queue depth, queue tags, and the replay send. |
| CloudFormation | Stack events for deploy markers. |
| DynamoDB | The failed-message store and the health snapshot table. |
| Athena and the cold-tier Iceberg tables | Cost reads and computed spend. |
| Cost Explorer | The billed spend in `us-east-1`. |
| OpenSearch, Neptune, S3 Vectors | The three consoles. |
| EventBridge | The service's events on source `media-lake.platform`. |
| API Gateway | The self-tests call each domain's health route, signed with SigV4. |

Other services depend on this one as follows.

| Consumer | Use |
|---|---|
| Every service stack | Its dead-letter queues feed the escalator through an event source mapping. |
| [Audit](../audit/overview.md) | Receives every platform event, including the console and inbox events. |
| [Connectors](../connectors/overview.md) | The queue-stats sampler wakes on the three inbox events. |

The escalator's function ARN is published to SSM and imported by the stacks that create managed
queues. One queue has no mapping: the Models async jobs dead-letter queue is read only by its
own consumer, which closes the job and publishes the terminal events. A second mapping would
split its messages.

## Security and tenancy

The service is cross-tenant by design. These checks guard every route.

- The edge authorizer enforces the permission in the route table. A route with no entry is
  denied.
- The handler re-checks plane membership. `require_observability_access` passes for any
  `platform.observability:*` scope or `platform:*`, so a route added without a table entry fails
  closed. `require_platform_admin` passes only for `platform.console:read`, `platform.console:execute`,
  `platform.console:*` or `platform:*`.

A tenant `*:*` grant and the administrator flag do not satisfy either check, because the
`platform.` prefix lies outside the tenant wildcard. `platform.observability` and `platform.console`
are separate so that an operator can hold the failed-message inbox without a shell for arbitrary
OpenSearch and Neptune commands.

Replay and discard are not behind `PLATFORM_CONSOLE_ALLOW_MUTATIONS`. They are the inbox's
purpose, and their scopes are separately grantable. The failed-message detail returns the
original message body, which makes that read as sensitive as the Neptune console.

Tenant scoping applies in three places:

- The inbox lists every tenant's failures, plus the unattributed `PLATFORM` partition. An
  optional `tenantId` narrows a view.
- `GET /platform/cost` reads the caller's own tenant only.
- Neptune presets and queries run against the caller's tenant. A query marked `crossTenant`
  needs a console write scope.

An unattributed failure is stored under `PLATFORM` and announced with tenant `PLATFORM`, so that
the audit service can attribute the event.

The API function reads and writes the failed-message store and the snapshot table, can send to
any queue named `{prefix}-{env}-*`, and runs on the shared console role. That role has no write
access to OpenSearch, Neptune or S3 Vectors. The escalator can read and delete from the same
queue names, write the store and put events on the bus.

## Limits

| Limit | Value |
|---|---|
| Stored payload per failed message | 128 KB, cut on a byte boundary and flagged `payload_truncated`. |
| Failed-message time-to-live | 90 days from the first write. |
| Items loaded for a group view or a bulk action | 500. |
| Page size of the event list | Default 50, at most 100. |
| Pending count per domain on the health payload | 200, then reported as capped. |
| Discard reason | 3 to 500 characters. |
| Console result size | 200,000 characters, then replaced by a truncated preview. |
| Neptune query text | 1 to 20,000 characters. |
| OpenSearch request path | 1 to 2,000 characters. |
| S3 Vectors `topK` | 1 to 100. |
| Custom health range | 10 minutes to 30 days, starting at most 455 days ago. |
| Cost window | At most 366 days, bounded on both ends. |
| API function timeout | 35 seconds. |
| Escalator reserved concurrency | 10. |

## Operations

| Signal | Source |
|---|---|
| `DlqEventEscalated`, `DlqEventUnattributed`, `DlqEventPayloadTruncated` | Escalator metrics. |
| `DlqEventEscalatedByQueue` | Escalator metric on `Domain` and `Queue`, and on `Domain`, `Queue` and `FailurePath`. |
| `ObservabilityTimelineRead` and the other read counters | One metric per route family. |
| `DlqInboxReplay`, `DlqInboxDiscard` and the other inbox counters | One metric per inbox route. |
| `ReconciliationRuns`, `DataUnavailable`, `ActionableDrift` | Reconciler heartbeat and alarm inputs. |

Each managed dead-letter queue has these alarms: one when its oldest message exceeds the stuck
threshold, which backs up a stopped escalator, and one when the escalator records a message
from it. The cost reconciler has a drift alarm and a staleness alarm. The alarms publish to the
platform alarm topic.

The failure modes of the health page degrade instead of failing. A missing snapshot table, a
failed tag lookup, a failed queue read or a failed marker read leaves that part empty and keeps
the rest. A missing failed-message store hides pending counts.

## Related

- [Domain layering](../../concepts/domain-layering.md)
- [API runtime](../../concepts/api-runtime.md)
- [Error classes](../../concepts/error-classes.md)
- [Event-driven architecture](../../concepts/event-driven-architecture.md)
- [Architecture](architecture.md), [API](api.md), [Events](events.md)
