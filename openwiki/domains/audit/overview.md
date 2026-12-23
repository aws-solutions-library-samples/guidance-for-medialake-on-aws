---
type: Domain Overview
id: domain-audit
title: Audit
description: The Audit service records every platform event with its emitter-declared semantics, serves the activity stream and its exports to administrators, applies retention, and verifies tenant erasure.
status: draft
owners:
- media-platform
resource_refs:
- domain-layer:domain-audit
sources:
- id: backend-src-audit
  title: backend/src/audit
  resource: ../../../backend/src/audit
- id: audit-stack
  title: infra/stacks/audit_service_stack.py
  resource: ../../../infra/stacks/audit_service_stack.py
- id: route-permissions
  title: backend/src/auth/custom_authorizer/route_permissions.py
  resource: ../../../backend/src/auth/custom_authorizer/route_permissions.py
- id: audit-config-model
  title: infra/config/models/merged_models.py
  resource: ../../../infra/config/models/merged_models.py
- id: opensearch-constants
  title: infra/constants/_services/opensearch.py
  resource: ../../../infra/constants/_services/opensearch.py
- id: cold-mappings
  title: backend/src/audit/infra/cold_mappings.py
  resource: ../../../backend/src/audit/infra/cold_mappings.py
- id: shared-activity
  title: layers/shared-utilities/python/shared_utilities/activity.py
  resource: ../../../layers/shared-utilities/python/shared_utilities/activity.py
- id: authorizer-severity-policy
  title: backend/src/auth/custom_authorizer/severity_policy.py
  resource: ../../../backend/src/auth/custom_authorizer/severity_policy.py
---

# Audit

## Purpose

The Audit service keeps the platform's event journal and serves it as the **activity stream**: one
page of "who did what" for a tenant administrator, and the same page under a cross-tenant lens for
a platform administrator. It receives every event that any Media Lake service publishes on the
application event bus, stores each one in three stores (a DynamoDB table, one OpenSearch index
family and a long-term Iceberg table), lets authorized callers list, facet, read and export the
trail, expires records when their retention ends, and records that a deleted tenant's data has
been erased in every domain that holds it.

## Responsibilities

The service owns:

- ingestion of every event with source `media-lake.*` into the audit table, the `activity-events`
  index and the cold table;
- the read API: `GET /activity` (search), `GET /activity/facets` (filter buckets),
  `GET /activity/<event_id>` (single record), and the asynchronous export
  (`POST /activity/export`, `GET /activity/export/<job_id>`);
- retry of failed index writes;
- retention: DynamoDB records expire through the table's native TTL, and the `activity-events`
  index family is rolled over and deleted by its lifecycle policy;
- the audit side of tenant deletion: erasing or retaining the tenant's audit data, and
  acknowledging with `TenantDataErased`;
- verification that every expected domain acknowledged a tenant's erasure, published as
  `TenantErasureVerified`;
- the `FgacDenial` event, published when OpenSearch refuses an audit read or write.

It does not own:

| Concern | Owner |
|---|---|
| Producing the events it records, and declaring each event's semantics (its `activity` block) | Each publishing service; see [events](events.md) |
| Authorization decisions, and the `AuthorizationDecision` event that records them | The custom authorizer; see [Authentication and authorization](../../concepts/authentication-authorization.md) |
| Starting a tenant deletion and publishing `TenantDeletionRequested` | [Tenants](../tenants/overview.md) |
| The OpenSearch domain, its roles and the index templates | The data plane stack |

## Key concepts

| Term | Meaning |
|---|---|
| Audit record | One platform event as stored: event identifier, tenant, source, detail type, detail, timestamp and an expiry. |
| Activity stream | The set of all audit records, searchable through `GET /activity`. A record exists for every event on the application bus whose source starts with `media-lake.`. |
| Activity block | The emitter-declared semantics every user-visible event carries in `detail.activity`: `actor` (`{id, type, label}`), `action` (a verb such as `updated`), `resource` (`{type, id, label}`) and `severity`. Built by `shared_utilities.activity` from a `ClassVar` declaration on the event class; a guardrail test fails the build when an event class declares neither a block nor an exemption. |
| Severity | One of `info`, `warning`, `error`, `critical`. The authorizer assigns a deny at least `warning`; emitters declare the rest. |
| Tenant scope | A query restricted to one tenant's records. |
| Platform scope | A query across all tenants, available only to callers holding `platform.activity:list` or `platform.activity:read`. |
| `SYSTEM` partition | The reserved tenant identifier under which events that belong to no customer tenant are stored. |
| Export job | One asynchronous export of up to 50,000 filtered rows as CSV or NDJSON, stored for 7 days. |
| Cold table | The Iceberg table `events` in the audit namespace of S3 Tables, which holds every event for the long term and is the permanent record once the hot stores expire. |
| Erasure acknowledgement | A `TenantDataErased` event that one domain publishes after it erases a deleted tenant's data. |
| Erasure verification | The decision that every domain in the expected set has acknowledged a tenant's erasure. |
| Erasure mode | `erase` or `retain`: what the service does with a deleted tenant's audit data. |

## Architecture

```mermaid
flowchart LR
    pub[Publishing services] --> bus{{Application event bus}}
    auth[Custom authorizer] --> bus
    bus -- "source media-lake.*" --> iq[[audit-ingest queue]]
    bus -- "source media-lake.*" --> aq[[audit-archive queue]]
    iq --> idx[index_audit_events]
    idx --> tbl[(audit table, native TTL)]
    idx --> act[(activity-events index)]
    idx -- failed write --> rq[[audit-index-retry queue]]
    rq --> retry[retry_index]
    retry --> act
    aq --> arch[archive_audit_events]
    arch --> cold[(Iceberg events table)]
    bus -- "TenantDeletionRequested, TenantDataErased" --> dep[deprovision_tenant]
    dep --> tbl
    dep --> cold
    dep --> bus
    client[Administrators] --> api[Activity API]
    api --> act
    api --> tbl
    api -- async invoke --> exp[export_activity]
    exp --> act
    exp --> s3[(runtime-data bucket, activity-exports/)]
```

The diagram shows two event queues that copy every platform event, the three stores they feed,
the retry path for failed index writes, the erasure worker that also writes back to the bus, the
read API and the export worker it invokes.

One rule on the application bus matches every event whose source starts with `media-lake.` and
targets both queues. The same bus carries the `AuthorizationDecision` events that the custom
authorizer publishes. A publishing failure never changes an authorization outcome. The service
deploys as `AuditServiceStack`. See [architecture](architecture.md) for each worker's trigger.

### Ingestion

The `index_audit_events` worker reads the `audit-ingest` queue in batches of 10, with partial
batch failure reporting. For each message it reads the event identifier, source, detail type,
detail and time from the event envelope and the tenant from `detail.tenant_id`. A message whose
detail has no `tenant_id` raises an error, so the message is retried and then dead-lettered.

For one event the worker performs two steps in order:

1. It writes the audit record to the audit table with a condition that the key does not exist, so
   a redelivered event does not overwrite the stored record. The record carries `expires_at`
   (the write time plus the retention days), which is the table's native TTL attribute. The table
   is the source of truth. When the tenant's erasure marker exists, the write is refused and the
   event is neither stored nor indexed.
2. It indexes the record in the `activity-events` write alias with the event identifier as the
   document identifier. The worker flattens the event's `activity` block onto top-level keyword
   fields (`actor_id`, `actor_type`, `actor_label`, `action_type`, `resource_type`,
   `resource_id`, `resource_label`, `severity`) and writes a one-line `summary` (actor label,
   action, resource, detail type) as the index's only full-text field. The actor label is the
   person's display name: the Cognito pre-token trigger adds a `name` claim (given and family
   name) to the access token, the custom authorizer forwards it as `displayName`, and
   `shared_utilities.activity` reads it, falling back to the email. A worker with no request
   context gets the name from its caller (the pipelines API sends `user_label` to the deploy
   worker). A severity outside the
   four levels clamps to `info`. An event without an `activity` block still ingests
   (deprecation fallback: `actor_id` from `detail.performed_by` when present, severity `info`),
   but its action and resource fields stay unset, so it is listable but not facetable.

When OpenSearch refuses the index write with an authorization error, the worker publishes
`FgacDenial` and does not retry. When OpenSearch fails in any other way, the worker sends
`{event_id, tenant_id}` to the `audit-index-retry` queue.

The worker converts every float in the detail to `Decimal` before the DynamoDB write, because
the DynamoDB resource layer rejects floats.

### Retry

The `retry_index` worker reads the retry queue in batches of 5. It loads the record from the audit
table and indexes it through the same gateway as the ingest worker, so a retried document is
identical to a first-pass one (semantics flattened, summary included). A message whose record is
missing from the table is logged and acknowledged. An authorization refusal publishes `FgacDenial`
and acknowledges the message. Any other index failure raises, so the queue redelivers the message
until it has been delivered five times in total and then moves it to the dead-letter queue.

### Cold archive

The `archive_audit_events` worker reads the `audit-archive` queue in batches of up to 1,000
messages, waiting up to 60 seconds to fill a batch. It runs with a reserved concurrency of one,
because an Iceberg table accepts one commit at a time. Each batch becomes one `MERGE` on
`(tenant_id, event_id)`, so a redelivered event updates the same row. A message that is not an
event envelope, has no tenant or event identifier, or contains a value that the `MERGE` cannot
render is returned alone as a batch item failure; the rest of the batch is written. SQS redelivers
the failed message and moves it to the dead-letter queue after 20 deliveries in total. A failed
`MERGE` returns every message of the batch as a failure, and the queue redelivers them the same way.

### Export

`POST /activity/export` writes a job record in the requester's tenant partition
(`TENANT#<tenant>` / `EXPORT#<job_id>`, status `pending`, a 7-day TTL) and invokes the
`export_activity` function asynchronously. The worker marks the job `running`, pages the
`activity-events` read alias with the same filter clauses as the list route (the parity is pinned
by a test), renders CSV (fixed columns; the `detail` cell is JSON text) or NDJSON, writes the file
to `activity-exports/<tenant>/<job_id>.<format>` in the shared runtime-data bucket, and marks the
job `complete` with the row count and whether the 50,000-row ceiling truncated it. A failure marks
the job `failed` with the reason. `GET /activity/export/<job_id>` reads the job from the
requester's own partition and answers only its requester — any other caller, including another
member of the same tenant holding `activity:export`, gets a 404 (a platform-scoped export file
holds other tenants' data, and the id's existence is not confirmed either). A `pending` or
`running` job older than an hour is reported `failed` (a Lambda timeout or out-of-memory kill
escapes the worker's own failure handling and would otherwise leave the record `running`
forever). When the job is complete, the route mints a fresh presigned download URL valid for
15 minutes — minted per read because a URL presigned by a Lambda role cannot outlive the role's
session credentials. A bucket lifecycle rule deletes export files at 7 days, matching the job
record's TTL.

### Retention

The audit table's native TTL deletes a record when its `expires_at` passes (the write time plus
`record_retention_days`, 30 by default). There is no purge worker and no purge schedule. The
`activity-events` index family is managed by an index lifecycle policy: an index rolls over at the
hot age (7 days by default), 50 GB or 100,000,000 documents, becomes read-only, and is deleted at
the retention age (30 days by default). The cold table is not purged by this service and is the
permanent record.

### Tenant erasure

The `deprovision_tenant` worker handles two detail types from one rule. It ignores events for the
tenant `default`, which it never erases or verifies, and events without `tenant_id`. It skips a
`TenantDataErased` event that names no `domain`, so that event is neither stored nor counted.

On `TenantDeletionRequested`, the worker applies the erasure mode. In `erase` mode it deletes
every item in the partition `TENANT#<tenant_id>` of the audit table except the tenant's deletion
and erasure events (`TenantDeleted`, `TenantDeletionRequested`, `TenantDataErased`,
`TenantErasureVerified`), which stay as proof of the wipe and as the record of who deleted the
tenant, and, where the cold tier is configured, does the same in the cold table. A kept row is
rewritten with no personal data (`backend/src/audit/domain/erasure_records.py`): its `detail` keeps only `tenant_id`,
`tenant_generation`, `event_id`, `at`, `erased_at`, `correlation_id`, `domain`, `action`,
`records_deleted`, `erasure_contract_version`, `verified`, `acked_domains`, `missing_domains` and the
numeric `counts`. `requested_by` and `performed_by` stay only when they start with `system:`, and
are otherwise set to an empty string. Every other field (names, emails, user ids, free text) is
removed. The `activity` block stays with its labels blanked: action, resource type and id,
severity, and the actor by its pseudonymous id (`user:<sub>`) and type. The kept documents of the
`activity-events` index are rewritten the same way (`backend/src/audit/infra/search_erasure.py`):
`actor_id` stays, `actor_label` and `resource_label` are blanked. The `ERASURE#<tenant_id>`
acknowledgements hold only a domain name and stay.

Domains emit events while they erase, so the worker first writes an erasure marker
(`ERASURE#<tenant_id>`, `STARTED`, never deleted) and only then deletes. Every writer honours it.
The hot writer reads the marker with a strongly consistent GetItem (once per tenant and batch) and
then does a plain conditional Put; a transaction on the marker made concurrent writers conflict. A
record can therefore land just after the marker is written. The window is closed by ordering: the
marker exists before the first wipe, and verification runs only after every domain has acknowledged,
when the closing erase pass removes anything written in between. After the marker, only the three erasure events are stored, with their detail
scrubbed; every other event is dropped before it is stored or indexed. The cold archiver reads the
marker once per tenant and batch and drops the same events. A MERGE cannot be conditional on another
store, so when the verification completes, the worker runs the hot and cold erase pass once more,
before it publishes `TenantErasureVerified`. In `retain` mode it deletes nothing and writes no marker.
In both modes it publishes `TenantDataErased` with `domain` `audit`, `action` `erased` or
`retained`, and the number of deleted records. In `erase` mode the worker also deletes the tenant's documents from the OpenSearch
`activity-events-*` indices (`backend/src/audit/infra/search_erasure.py`), in the same two passes
(before the ack, and again before `TenantErasureVerified`). It runs a bounded `_delete_by_query` on
the `tenant_id` term (5,000 documents per call, scroll batches of 500 kept for one minute, no `slices`, which the role could not run; a 429 "too many scroll contexts" from other erasures running at once is retried up to 6 times with jittered exponential backoff, a WARNING per retry and an ERROR only when the tries run out), excluding
the three erasure events, then rewrites any of those it finds with the same scrub as the table rows
(`detail` and the flattened semantic fields cut to the kept values, actor, description, resource
label, IP and user agent cleared). The `activity-audit` role already holds `write`, which includes
`indices:data/write/delete/byquery`; no role change was needed. Any OpenSearch failure, a
timed-out call, or documents still counted afterwards raises (the calls never ask for a refresh, which
the role may not run; a document indexed just before the delete is not searchable until the 30-second index refresh, so the delete cannot see it; each non-zero leftover count is followed by a pause of 5 seconds and another delete round, up to 12 times; the rounds log at INFO and only the last failure raises), so no ack goes out. An index the
lifecycle policy has made read-only refuses the delete, so a tenant with documents in such an
index fails the erasure until the write block is lifted. The erase pass also sweeps the two
legacy pre-rebuild index families (`audit-logs-*`, `activity-logs-*`), which still hold tenant
personal data on a deployment upgraded in place (a wildcard matching no index is a no-op), and
deletes the tenant's export files under `activity-exports/<tenant_id>/` in the runtime-data
bucket — each file is a snapshot of the same data, and the erasure contract does not wait for
the 7-day lifecycle rule. A failure in any of these raises, so no ack goes out while data
remains.

On `TenantDataErased` from any domain, including its own, the worker stores the acknowledgement
at `ERASURE#<tenant_id>`, `ACK#<domain>`, reads all acknowledgements for the tenant, and
compares them with the expected set. When every expected domain has acknowledged, it publishes
`TenantErasureVerified` with the acknowledged domains. The expected set is `tenants`, `users`,
`teams`, `collections`, `audit`, `entities`, `agents`, `templates`, `me`,
`pipeline-state`, `indexes`, `assets`, `connectors`, `notifications`, `authz-projection`, `search-saved-matches`, `permissions` and `config`. `collections` is acknowledged by the Collections erasure sweeper,
`authz-projection` by the Auth worker that deletes the tenant's projection rows and `search-saved-matches` by the
Search worker that deletes the tenant's saved matches, match state, search-config rows and percolator index. `permissions` and `config` are acknowledged by the workers that delete the tenant's rows in the `permissions` and `config` tables. An acknowledgement from
a domain outside the set is stored and never blocks verification. While a domain is missing, no
event is published.

## Data model

```mermaid
erDiagram
    TENANT ||--o{ AUDIT_RECORD : "has, in partition TENANT#id"
    TENANT ||--o{ ERASURE_ACK : "has, in partition ERASURE#id"
    TENANT ||--o{ EXPORT_JOB : "has, in partition TENANT#id"
    AUDIT_RECORD ||--o| ACTIVITY_DOCUMENT : "is indexed as"
    AUDIT_RECORD ||--o| COLD_ROW : "is archived as"
    AUDIT_RECORD {
        string partition_key PK "TENANT#tenant_id"
        string SK "AUDIT#event_id"
        string event_id
        string tenant_id
        string source
        string detail_type
        map detail
        string timestamp
        number expires_at "native TTL"
        string source_region
        string source_account_id
    }
    ERASURE_ACK {
        string partition_key PK "ERASURE#tenant_id"
        string SK "ACK#domain"
        string domain
    }
    EXPORT_JOB {
        string partition_key PK "TENANT#tenant_id"
        string SK "EXPORT#job_id"
        string status
        string format
        string s3_key
        number expires_at "native TTL, 7 days"
    }
    COLD_ROW {
        string tenant_id
        string event_id
        string event_date
        string detail "canonical JSON text"
    }
```

The diagram shows the three row kinds of the audit table and the two projections of an audit
record.

| Store | Contents | Key | Retention |
|---|---|---|---|
| Audit table (DynamoDB, `audit`) | Audit records, erasure acknowledgements and export jobs | `PK`, `SK` | Records: the table's native TTL on `expires_at` (write time plus `record_retention_days`). Export jobs: 7-day TTL. Acknowledgements: kept. |
| `activity-events` index (OpenSearch) | One document per event: the envelope fields, the flattened semantics (`actor_id`, `actor_type`, `actor_label`, `action_type`, `resource_type`, `resource_id`, `resource_label`, `severity`), a `summary` text line, `detail`, `timestamp`, `ingested_at`, `source_region`, `source_account_id` | Document identifier `event_id` | Deleted with its index by the lifecycle policy (30 days total by default). |
| `events` table (S3 Tables, Iceberg) | `tenant_id`, `event_id`, `source`, `detail_type`, `occurred_at`, `event_date`, `source_region`, `source_account_id`, `detail` | Merge key `(tenant_id, event_id)` | Kept until a tenant erasure deletes the tenant's rows. |
| Runtime-data bucket, `activity-exports/` prefix | Export files `<tenant>/<job_id>.<csv|ndjson>` | S3 key | Deleted by a lifecycle rule at 7 days. |

`source_region` and `source_account_id` come from `detail.sourceRegion` and `detail.sourceAccountId`
in the audit table and the index, so they are often null. The cold table takes them from
the envelope `region` and `account`.

The `activity-events` mapping is strict. `summary` is its only full-text field; every filterable
field is a bare keyword. It maps `detail` as an object that is stored but not indexed field by
field, so payloads of any shape cannot exhaust the field limit; only the top-level fields are
searchable. The index has one shard and one replica and refreshes every 30 seconds. Only the read
alias is declared in the template's `aliases` block — the write alias is owned by the lifecycle
policy's rollover.

No other backend service reads these stores. The cold table's schema is declared once in
`backend/src/audit/infra/cold_mappings.py` and read by both the stack and the archiver.

## Interfaces

| Interface | Reference |
|---|---|
| HTTP API, `/activity` | [API](api.md) |
| Events published and consumed | [Events](events.md) |
| Components, triggers and stores | [Architecture](architecture.md) |

| Route | Permission |
|---|---|
| `GET /activity` | `activity:list` |
| `GET /activity/facets` | `activity:list` |
| `GET /activity/<event_id>` | `activity:read` |
| `POST /activity/export` | `activity:export` |
| `GET /activity/export/<job_id>` | `activity:export` |
| `GET` `/activity/health` | `platform.observability:read` |

The permission table in `backend/src/auth/custom_authorizer/route_permissions.py` is
authoritative. The handlers apply a second rule on top of it (`backend/src/audit/api/scope.py`): a
caller holding `platform.activity:list` or `platform.activity:read` is a platform caller. A
tenant-wide `*:*` grant does not satisfy a `platform.*` permission, so a tenant administrator is
never a platform caller.

Query rules for `GET /activity` (and, with the same parameters, `/activity/facets` and the export):

- A tenant caller is always scoped to the tenant of the request context. A `tenantId` parameter
  is ignored.
- A platform caller who names `tenantId` queries that tenant. A platform caller who passes
  `platformScope` as `1`, `true` or `yes` without `tenantId` queries all tenants. A platform
  caller who passes neither is scoped to the context tenant.
- The filters are `detailType` (exact match on the detail type; `eventType` is an alias),
  `source`, `actorId`, `actorType`, `actionType`, `resourceType`, `resourceId` and `severity`
  (exact matches on the flattened fields), `q` (a full-text match on `summary`, all words
  required), and `createdAfter` / `createdBefore` (inclusive bounds on `timestamp`), plus
  `cursor` and `pageSize`. Every parameter is also accepted in snake case.
- `AuthorizationDecision` events are excluded unless `includeAuthDecisions` is truthy — the
  authorizer's permit/deny stream is its own tab in the UI, not part of the default view.
- Results are sorted by `timestamp` then `event_id`, newest first. The cursor is the base64 of the
  last hit's sort values and resumes strictly after it (`search_after`), so events sharing a
  timestamp are never skipped or repeated at a page boundary. A cursor is returned only when the
  page is full.
- A search with neither a tenant nor platform scope is refused.

`GET /activity/facets` returns bucket counts for `action_type`, `resource_type`, `severity`,
`source`, `detail_type` and `actor_id` (each actor bucket carries the display label recorded at
emit time), under the same scope and filters as the list.

`GET /activity/<event_id>` reads the index first and falls back to the audit table for a
tenant-scoped read (a record can outlive its index document). A platform caller may name the
owning tenant with `tenantId`, which is the only way to open a record in another tenant's
partition or in the `SYSTEM` partition. A tenant caller reads only the context tenant. A missing
record returns `NOT_FOUND`.

Error codes:

| Code | Status | Condition |
|---|---|---|
| `FORBIDDEN` | 403 | OpenSearch refuses the search with an authorization error, or the caller has neither a tenant nor platform scope; the route also publishes `FgacDenial`. |
| `NOT_FOUND` | 404 | The record or export job does not exist in the caller's scope. |
| `VALIDATION_ERROR` / `BAD_REQUEST` | 400 | `pageSize` is out of range, or the cursor is malformed. |

The shared error catalog is in `layers/shared-utilities/python/shared_utilities/exceptions.py`.
Other OpenSearch failures are not caught by the list route.

## Configuration

The deployment configuration section `audit` carries these keys. The section also holds log
retention keys that belong to the platform's infrastructure logging and not to this service.

| Key | Default | Constraint | Effect |
|---|---|---|---|
| `record_retention_days` | 30 | At least 1 | Sets `AUDIT_DYNAMO_RETENTION_DAYS`: the offset of `expires_at` at write time. The table's native TTL deletes the record when it passes. |
| `index_hot_days` | 7 | At least 1 | Age at which an `activity-events` index rolls over. |
| `index_retention_days` | 30 | At least 2, and greater than `index_hot_days` | Age at which an `activity-events` index is deleted. A change applies to indices created after it. |
| `tenant_deletion` | `erase` | `erase` or `retain` | The erasure mode. Sets `AUDIT_ERASURE_MODE`. |

Environment variables that the stack sets on the functions: `AUDIT_TABLE_NAME`,
`ACTIVITY_EVENTS_WRITE_ALIAS`, `ACTIVITY_EVENTS_READ_ALIAS`, `AUDIT_INDEX_RETRY_QUEUE_URL`,
for the API `ACTIVITY_EXPORT_FUNCTION_NAME` and `ACTIVITY_EXPORTS_BUCKET`, for the export worker
`ACTIVITY_EXPORTS_BUCKET`, and for the archiver and the erasure worker `COLD_CATALOG`,
`COLD_NAMESPACE`, `COLD_TABLE` and `COLD_WORKGROUP`. An erasure mode that is neither `erase` nor
`retain` is treated as `erase`.

The authorizer's decision stream has its own knobs (`backend/src/auth/custom_authorizer/severity_policy.py`):
`AUDIT_SEVERITY_OVERRIDES` maps an action verb to a severity (a deny is never lowered below
`warning`), and `AUDIT_MIN_SEVERITY` (default `info`, emit everything) drops decisions below a
level at emit time.

## Dependencies

| Calls | For |
|---|---|
| DynamoDB | The audit table. |
| OpenSearch | The `activity-events` index family, through the activity-audit role. |
| SQS | The ingest, retry and archive queues. |
| S3 | Export files under `activity-exports/` in the runtime-data bucket. |
| Lambda | The API's asynchronous invoke of the export worker. |
| S3 Tables, Athena | The cold table: `MERGE` for the archiver, `DELETE` for the erasure worker. |
| EventBridge | Publishing `FgacDenial`, `TenantDataErased` and `TenantErasureVerified`. |
| Systems Manager | The OpenSearch endpoint, the KMS key, the network, the API authorizer and the runtime-data bucket, read at deploy time. |

| Called by | For |
|---|---|
| The web application and administrators | The `/activity` routes. |
| Every service that publishes events | Recording, through the bus. |
| Tenants | `TenantDeletionRequested`, which starts the erasure. |
| Every domain in the expected set | `TenantDataErased`, which feeds the verification. |

## Security and tenancy

- Every audit record key starts with `TENANT#<tenant_id>`, and the search adds a `tenant_id`
  term for every tenant-scoped query.
- Only callers with `platform.activity:list` or `platform.activity:read` can read across tenants or
  name another tenant. A tenant `*:*` grant never confers these.
- Export jobs live in the requester's own partition: no caller can poll or download another
  user's export. The export file's presigned URL lives 15 minutes and is minted per read.
- The export worker's S3 access and the API's read access are scoped to the
  `activity-exports/` prefix of the shared runtime-data bucket, never the bucket.
- The audit table uses a customer-managed KMS key.
- The API, the index worker, the retry worker and the erasure worker run with one shared role
  whose OpenSearch access is index-level fine-grained; the export worker has its own function but
  the same index-read scope. An OpenSearch refusal is recorded as `FgacDenial` and not retried.
- The archiver has its own role and no OpenSearch access. Access to the cold table is governed by
  IAM and Lake Formation; the table has no object lock.
- Events with the reserved `SYSTEM` tenant are stored like any other and are readable only by
  platform callers.
- The service never erases the tenant `default`.

## Limits

| Limit | Value |
|---|---|
| Page size | Default 20, maximum 100 |
| Export ceiling | 50,000 rows per job, paged 1,000 at a time |
| Export job and file lifetime | 7 days |
| Ingest batch | 10 messages, at most 40 concurrent executions |
| Ingest queue deliveries before the dead-letter queue | 3 |
| Retry batch | 5 messages |
| Retry queue deliveries before the dead-letter queue | 5 |
| Archive batch | Up to 1,000 messages or 60 seconds |
| Archive queue deliveries before the dead-letter queue | 20 |
| Archive concurrency | 1 |
| Erasure rule retries | 3 attempts, then a dead-letter queue |
| Audit record retention | `record_retention_days` (30 by default), native TTL |
| `activity-events` index rollover | At the hot age (7 days by default), 50 GB or 100,000,000 documents |

The ingest and retry queues have a visibility timeout of 360 seconds. The archive queue has one
of six minutes.

## Operations

- Each queue has a dead-letter queue with a depth alarm that notifies the platform alarm topic:
  `audit-ingest`, `audit-index-retry`, `audit-archive` and `audit-deprovision`.
- The export worker publishes `ActivityExportCompleted` and `ActivityExportFailed`. The erasure
  worker publishes `TenantAuditRecordsErased`, `TenantAuditRecordsRetained` and
  `TenantErasureVerified`.
- `GET` `/activity/health` checks the audit table and the `activity-events-read` alias and reports
  the result.
- A tenant whose verification never publishes is missing an acknowledgement from one expected
  domain. The erasure worker logs the acknowledged and the missing domains for every
  acknowledgement it records.

## Related

- [Events](events.md)
- [Architecture](architecture.md)
- [API](api.md)
- [Domain layering](../../concepts/domain-layering.md)
- [API runtime](../../concepts/api-runtime.md)
- [Tenancy](../../concepts/tenancy.md)
- [Event-driven architecture](../../concepts/event-driven-architecture.md)
- [Tenants](../tenants/overview.md)
