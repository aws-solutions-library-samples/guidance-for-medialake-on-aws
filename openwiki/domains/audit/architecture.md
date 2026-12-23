---
type: Domain Reference
title: Audit architecture
description: The components of the Audit service, what triggers each worker, the stores it uses, and code-derived structural facts.
status: draft
owners:
- media-platform
resource_refs:
- domain-layer:domain-audit
sources:
- id: audit-stack
  title: infra/stacks/audit_service_stack.py
  resource: ../../../infra/stacks/audit_service_stack.py
- id: audit-api-handler
  title: backend/src/audit/api/handler.py
  resource: ../../../backend/src/audit/api/handler.py
- id: audit-workers
  title: backend/src/audit/workers
  resource: ../../../backend/src/audit/workers
- id: audit-domain
  title: backend/src/audit/domain
  resource: ../../../backend/src/audit/domain
- id: audit-infra
  title: backend/src/audit/infra
  resource: ../../../backend/src/audit/infra
provenance:
  extracted:
  - '5 HTTP route(s) parsed from @app.<verb>() decorators (verb+path).'
  - '3 event class(es) defined in domain/events.py; 0 class(es) confirmed emitted via a direct publish_event(Class(...)) call.'
  - 'Emission mechanisms detected: none detected via known patterns, publish_event(variable).'
  - 'CDK detail_type patterns in the service stack: TenantDataErased, TenantDeletionRequested.'
  - 'DynamoDB table_name values declared in the service stack: "audit", ColdTier.AUDIT_EVENTS_TABLE.'
  - '5 worker directory/directories with handler.py.'
  inferred:
  - The components, triggers and stores of the Audit service.
---

# Audit architecture

## Components

```mermaid
flowchart LR
    client[API clients] --> gw[API Gateway]
    gw --> api[Activity API function]
    api --> os[(activity-events index)]
    api --> tbl[(audit table)]
    api -- async invoke --> exp[Export worker]
    exp --> os
    exp --> s3[(runtime-data bucket)]
    bus{{Application event bus}} -- "source media-lake.*" --> iq[[audit-ingest]]
    bus -- "source media-lake.*" --> aq[[audit-archive]]
    iq --> idx[Index worker]
    idx --> tbl
    idx --> os
    idx --> rq[[audit-index-retry]]
    rq --> retry[Retry worker]
    retry --> os
    aq --> arch[Archiver]
    arch --> cold[(Iceberg events table)]
    bus -- "cascade detail types" --> dep[Erasure worker]
    dep --> tbl
    dep --> cold
    dep --> bus
```

The diagram shows the API function that reads the two stores and invokes the export worker, the
two queues fed by the event bus, the workers that write the stores, and the erasure worker that
reads and writes the bus.

`AuditServiceStack` deploys the service. The Activity API (`backend/src/audit/api/`) serves every
route under `/activity` in one function behind the shared REST API. The API function and the four
Lambda workers `index_audit_events`, `retry_index`, `export_activity` and `deprovision_tenant` run
with the shared activity-audit role; all of them call OpenSearch. There is no purge worker: the
audit table expires records through its native TTL. The archiver runs with its own role, has no
OpenSearch access and does not use the audit table.

## Workers

| Worker | Trigger | Purpose |
|---|---|---|
| `index_audit_events` | The `audit-ingest` queue: batch of 10, at most 40 concurrent executions, partial batch failures | Write the audit record (with its TTL) and index it, with its flattened semantics, in `activity-events`. |
| `retry_index` | The `audit-index-retry` queue: batch of 5, partial batch failures | Re-index one record into `activity-events` from the table, through the same gateway as ingest. |
| `export_activity` | Asynchronous invoke by the API's `POST /activity/export` | Page the index under the request's filters, write a CSV or NDJSON file to the runtime-data bucket, update the job record. |
| `archive_audit_events` | The `audit-archive` queue: batch of up to 1,000 messages within a 60-second window, reserved concurrency 1 | Merge a batch of events into the Iceberg table in one commit. |
| `deprovision_tenant` | Rule `TenantErasureCascadeRule` on `TenantDeletionRequested` and `TenantDataErased`; three retries and a dead-letter queue | Erase or retain a deleted tenant's audit data, record acknowledgements, and verify the cascade. |

The ingest consumer is capped at 40 concurrent executions. Only the ingest worker writes to the
`audit-index-retry` queue.

## Stores

| Store | Declared as | Used by |
|---|---|---|
| Audit table | DynamoDB table `audit`, customer-managed KMS key, native TTL on `expires_at` | The API and every worker except the archiver |
| `activity-events` index | Read alias `activity-events-read` (template-declared) and write alias `activity-events-write` (owned by the lifecycle policy's rollover), lifecycle policy `activity-events-policy` | Ingest and retry workers write; the API and the export worker read; the erasure worker deletes a deleted tenant's documents |
| Runtime-data bucket, `activity-exports/` prefix | Shared bucket; the prefix is the domain boundary, with a 7-day expiry rule | The export worker writes; the API presigns reads |
| Iceberg `events` table | S3 Tables, audit namespace, schema in `backend/src/audit/infra/cold_mappings.py` | The archiver writes; the erasure worker deletes |

The data model and retention of each store are in [overview](overview.md#data-model).

## Related

- [Overview](overview.md)
- [Events](events.md)
- [API](api.md)

---

Every section from here to the end of the page is derived from the code by
`tools/knowledge/refresh_structural_facts.py` and is not edited by hand.

## Structural facts

<!-- generated:facts:begin -->
## HTTP API (5 routes, verified from decorators)

- **GET** (4): `/activity`, `/activity/<event_id>`, `/activity/export/<job_id>`, `/activity/facets`
- **POST** (1): `/activity/export`

## Events

Defined in `domain/events.py` (3): `FgacDenial`, `TenantDataErased`, `TenantErasureVerified`.

No direct `publish_event(Class(...))` call was found.

> Emission also uses indirection (publish_event(variable)), so the confirmed-direct list is a **lower bound**; the full emitted set was not exhaustively traced.

## Consumed events (registry)

`contracts/consumers.json` registers this domain as consuming: `agent-audit-recorded`, `collection-created`, `collection-deleted`, `collection-grant-revoked`, `collection-granted`, `collection-item-added`, `collection-item-removed`, `collection-owner-changed`, `collection-purged`, `collection-recovered`, `collection-updated`. Corroborate with the domain CDK rule before treating as live.

## CDK EventBridge detail-type patterns

`TenantDataErased`, `TenantDeletionRequested`

Literal/symbolic patterns from the service stack; symbolic constants are not rewritten as guessed wire values.

## Worker directories with handler.py (5)

`archive_audit_events`, `deprovision_tenant`, `export_activity`, `index_audit_events`, `retry_index`

Trigger type (queue/stream/schedule/rule) is not inferred from the name; check the CDK event source.

## Python domain modules (5)

`erasure_records`, `erasure_verification`, `events`, `exceptions`, `models`

## DynamoDB tables (declared in service stack)

`"audit"`, `ColdTier.AUDIT_EVENTS_TABLE`

## shared_utilities imports (AST)

`(root)`, `cold_store`, `events`, `health_route`, `models`, `pagination`, `service_signing`, `service_urls`
<!-- generated:facts:end -->
