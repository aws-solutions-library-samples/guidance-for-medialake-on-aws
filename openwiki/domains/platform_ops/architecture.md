---
type: Domain Reference
title: Platform Ops architecture
description: The components of the Platform Ops service, what triggers each function, the stores it uses, and code-derived structural facts.
status: draft
owners:
- media-platform
resource_refs:
- stack:PlatformConsoleServiceStack
- domain-layer:domain-platform_ops
sources:
- id: platform-console-stack
  title: infra/stacks/platform_console_service_stack.py
  resource: ../../../infra/stacks/platform_console_service_stack.py
- id: dlq-escalator-construct
  title: infra/constructs/domain/dlq_escalator.py
  resource: ../../../infra/constructs/domain/dlq_escalator.py
- id: platform-ops-handler
  title: backend/src/platform_ops/api/handler.py
  resource: ../../../backend/src/platform_ops/api/handler.py
- id: platform-ops-workers
  title: backend/src/platform_ops/workers
  resource: ../../../backend/src/platform_ops/workers
provenance:
  extracted:
  - '33 HTTP route(s) parsed from @app.<verb>() decorators (verb+path).'
  - '0 event class(es) defined in domain/events.py; 4 class(es) confirmed emitted via a direct publish_event(Class(...)) call.'
  - 'Emission mechanisms detected: direct_publish_event_class.'
  - '2 worker directory/directories with handler.py.'
  inferred:
  - The components, triggers and stores of the Platform Ops service.
---

# Platform Ops architecture

## Components

```mermaid
flowchart LR
    ops[Operators] --> gw[API Gateway]
    gw --> api[Platform API function]
    api --> snap[(platform-health-snapshots)]
    api --> store[(platform-dlq-events)]
    api --> cw[CloudWatch]
    api --> tag[Tagging API, SQS, CloudFormation]
    api --> athena[Athena]
    api --> os[(OpenSearch)]
    api --> neptune[(Neptune)]
    api --> s3v[(S3 Vectors)]
    api --> bus{{Event bus}}
    api -- replay --> queues[Source queues]
    dlq[Dead-letter queues] --> esc[DLQ escalator]
    esc --> store
    esc --> bus
    sched[Schedule] --> rec[Cost reconciler]
    rec --> athena
    rec --> ce[Cost Explorer]
    rec --> cw
```

The diagram shows the functions of the service, the stores and AWS services each one
uses, and the event bus.

`PlatformConsoleServiceStack` deploys the Platform API function and the cost reconciler. The
data plane stack deploys the escalator and the failed-message store. The API function serves
every route under `/platform` from `backend/src/platform_ops/api/`, in the VPC, with 1,769 MB of
memory and a 35 second timeout. It runs on the data plane's console role, extended for the inbox
and the observability reads.

The escalator and the reconciler use the background profile, with 1,024 MB and a 5 minute
timeout.

## Workers

| Worker | Trigger | Purpose |
|---|---|---|
| `dlq_escalator` | An SQS event source mapping on every managed dead-letter queue. | Store each dead-lettered message and announce it. |
| `cost_reconciler` | Schedule, hours 5, 11, 17 and 23 UTC; a manual invocation from the API. | Compare computed spend with the AWS bill and publish the drift. |

The escalator reports batch item failures, so a record that fails to store is delivered again
and the rest of its batch is not.

## Stores

| Store | Content | Owner |
|---|---|---|
| `platform-dlq-events` | Failed messages, with `GSI1`, `GSI2` and `GSI3`, and a 90 day time-to-live. | The data plane stack. |
| `platform-health-snapshots` | Cached health payloads, with a 1 hour time-to-live. | The data plane stack. |
| Cold-tier cost tables | Published cost facts, read through Athena. | The domains that publish them. |
| `reports` bucket | Athena query results and connector sync manifests and reports. | The data plane stack. |

The stacks that grant access to the failed-message store import it by name from SSM parameters,
so they do not depend on the data plane at build time.

### The reports bucket

`DataPlaneStack` owns one `reports` bucket (`ReportsBucket`, prefix layout and expiry in
`infra/constants/_services/reports.py`) for regenerable output: Athena query results and connector sync
manifests and reports. Each producer owns one prefix: `athena-cold/{domain}/{purpose}/` (one
workgroup per cold-tier domain, plus `athena-cold/conformed/`) expires at 7 days,
`athena-cost-analytics/` at 30, and `connector-sync/` at 30. There is no bucket-wide expiry,
because S3 applies the earlier of two rules. Domain stacks find the bucket by its deterministic
name and grant themselves a prefix through `grant_reports_prefix`; no principal holds the whole
bucket, which `infra/tests/stacks/test_reports_bucket_grants.py` enforces on the synthesized app.

## Alarms

| Alarm | Watches |
|---|---|
| `{queue}-escalated` | A message recorded from a dead-letter queue. |
| Dead-letter depth alarm | The oldest message in a dead-letter queue. |
| `{prefix}-{env}-cost-drift` | `ActionableDrift` of the reconciler. |
| `{prefix}-{env}-cost-reconciler-stale` | `ReconciliationRuns` of the reconciler. |

## Related

- [Overview](overview.md)
- [Events](events.md)
- [API](api.md)

---

Every section from here to the end of the page is derived from the code by
`tools/knowledge/refresh_structural_facts.py` and is not edited by hand.

## Structural facts

<!-- generated:facts:begin -->
## HTTP API (33 routes, verified from decorators)

- **GET** (20): `/platform/cost`, `/platform/cost/reconciliation`, `/platform/observability/dlq/events`, `/platform/observability/dlq/events/<event_id>`, `/platform/observability/dlq/groups`, `/platform/observability/health`, `/platform/observability/health/<domain>`, `/platform/observability/markers`, `/platform/observability/metrics`, `/platform/observability/queues`, `/platform/observability/service/<domain>`, `/platform/observability/timeline`, `/platform/services/neptune/health`, `/platform/services/neptune/tools`, `/platform/services/opensearch/health`, `/platform/services/opensearch/tools`, `/platform/services/s3vectors/health`, `/platform/services/s3vectors/indexes`, `/platform/services/s3vectors/indexes/<index>`, `/platform/services/s3vectors/tools`
- **POST** (13): `/platform/cost/reconciliation`, `/platform/observability/dlq/events/<event_id>/discard`, `/platform/observability/dlq/events/<event_id>/replay`, `/platform/observability/dlq/events/<event_id>/replay-modified`, `/platform/observability/dlq/groups/<group_id>/discard`, `/platform/observability/dlq/groups/<group_id>/replay`, `/platform/observability/selftest/<domain>`, `/platform/services/neptune/query`, `/platform/services/neptune/tools/<tool_id>`, `/platform/services/opensearch/query`, `/platform/services/opensearch/tools/<tool_id>`, `/platform/services/s3vectors/query`, `/platform/services/s3vectors/tools/<tool_id>`

## Events

No `domain/events.py` class definitions in this package.

Confirmed emitted via direct `publish_event(Class(...))` (4): `DlqEventDiscarded`, `DlqEventEscalated`, `DlqEventReplayed`, `ServiceConsoleCommandExecuted`.

## Worker directories with handler.py (2)

`cost_reconciler`, `dlq_escalator`

Trigger type (queue/stream/schedule/rule) is not inferred from the name; check the CDK event source.

## Python domain modules (6)

`cost_reconciliation`, `escalation`, `inbox`, `tenant_attribution`, `time_range`, `timeline`

## shared_utilities imports (AST)

`(root)`, `cold_store`, `dlq_events`, `error_taxonomy`, `events`, `exceptions`, `health`, `metrics_gateway`, `models`, `request_context`, `service_signing`, `sqs_send`, `time_utils`
<!-- generated:facts:end -->
