---
type: Domain Overview
id: domain-audit
title: Audit
description: The Audit service records every platform event, serves the searchable trail to administrators, applies retention, and verifies tenant erasure.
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
- id: authorizer-audit-emitter
  title: backend/src/auth/custom_authorizer/audit_emitter.py
  resource: ../../../backend/src/auth/custom_authorizer/audit_emitter.py
---

# Audit

## Purpose

The Audit service keeps the platform's event journal. It receives every event that any Media Lake
service publishes on the application event bus, stores each one in four stores (a DynamoDB table,
two OpenSearch indices and a long-term Iceberg table), lets authorized callers list and read the
trail, removes records when their retention ends, and records that a deleted tenant's data has
been erased in every domain that holds it.

## Responsibilities

The service owns:

- ingestion of every event with source `media-lake.*` into the audit table, the `audit-logs`
  index, the `activity-logs` index and the cold table;
- the read API: `GET /audit` (search) and `GET /audit/<event_id>` (single record);
- retry of failed index writes;
- retention of audit records in DynamoDB, and the lifecycle policy of the `audit-logs` index;
- the audit side of tenant deletion: erasing or retaining the tenant's audit data, and
  acknowledging with `TenantDataErased`;
- verification that every expected domain acknowledged a tenant's erasure, published as
  `TenantErasureVerified`;
- the `FgacDenial` event, published when OpenSearch refuses an audit read or write.

It does not own:

| Concern | Owner |
|---|---|
| Producing the events it records | Each publishing service; see [events](events.md) |
| Authorization decisions, and the `AuthorizationDecision` event that records them | The custom authorizer; see [Authentication and authorization](../../concepts/authentication-authorization.md) |
| Starting a tenant deletion and publishing `TenantDeletionRequested` | [Tenants](../tenants/overview.md) |
| The OpenSearch domain, its roles and the index templates | The data plane stack |
| Reading the `activity-logs` index | No route of this service reads it; the index is written only |

## Key concepts

| Term | Meaning |
|---|---|
| Audit record | One platform event as stored: event identifier, tenant, source, detail type, detail, timestamp and an expiry. |
| Event journal | The set of all audit records. A record exists for every event on the application bus whose source starts with `media-lake.`. |
| Tenant scope | A query restricted to one tenant's records. |
| Platform scope | A query across all tenants, available only to callers holding `platform.audit:list` or `platform.audit:read`. |
| `SYSTEM` partition | The reserved tenant identifier under which events that belong to no customer tenant are stored. |
| Activity document | A structured projection of an audit record (actor, action, resource) written to the `activity-logs` index. |
| Cold table | The Iceberg table `events` in the audit namespace of S3 Tables, which holds every event for the long term. |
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
    idx --> tbl[(audit table)]
    idx --> alogs[(audit-logs index)]
    idx --> actlogs[(activity-logs index)]
    idx -- failed write --> rq[[audit-index-retry queue]]
    rq --> retry[retry_index]
    retry --> alogs
    retry --> actlogs
    aq --> arch[archive_audit_events]
    arch --> cold[(Iceberg events table)]
    sched[Daily schedule] --> purge[purge_old_events]
    purge --> tbl
    bus -- "TenantDeletionRequested, TenantDataErased" --> dep[deprovision_tenant]
    dep --> tbl
    dep --> cold
    dep --> bus
    client[Administrators] --> api[Audit API]
    api --> alogs
    api --> tbl
```

The diagram shows two event queues that copy every platform event, the four stores they feed,
the retry path for failed index writes, the scheduled purge, the erasure worker that also writes
back to the bus, and the read API.

One rule on the application bus matches every event whose source starts with `media-lake.` and
targets both queues. The same bus carries the `AuthorizationDecision` events that the custom
authorizer publishes. A publishing failure never changes an authorization outcome. The service deploys as `AuditServiceStack`. See
[architecture](architecture.md) for each worker's trigger.

### Ingestion

The `index_audit_events` worker reads the `audit-ingest` queue in batches of 10, with partial
batch failure reporting. For each message it reads the event identifier, source, detail type,
detail and time from the event envelope and the tenant from `detail.tenant_id`. A message whose
detail has no `tenant_id` raises an error, so the message is retried and then dead-lettered.

For one event the worker performs three steps in order:

1. It writes the audit record to the audit table with a condition that the key does not exist, so
   a redelivered event does not overwrite the stored record. The worker still performs steps 2
   and 3, which are idempotent by document identifier. The table is the source of truth.
2. It indexes the record in the `audit-logs` write alias with the event identifier as the document
   identifier. The worker promotes `detail.performed_by` and `detail.severity` to top-level
   fields so that the API can filter on them.
3. It indexes an activity document in the `activity-logs` write alias with the identifier
   `act-<event_id>`.

When OpenSearch refuses a write with an authorization error, the worker publishes `FgacDenial`
and does not retry. A refusal in step 2 also skips step 3. When OpenSearch fails in any other
way, the worker sends `{event_id, tenant_id}` to the `audit-index-retry` queue; a failed step 3
adds `"stream": "activity"`.

The worker converts every float in the detail to `Decimal` before the DynamoDB write, because
the DynamoDB resource layer rejects floats.

The activity document derives its fields from the detail:

| Field | Source |
|---|---|
| `actor_id` | The first present of `performed_by`, `actor_id` and the `created_by`, `updated_by`, `deleted_by`, `added_by`, `removed_by`, `restored_by`, `granted_by`, `revoked_by`, `replaced_by`, `enabled_by`, `disabled_by`, `initiated_by`, `cancelled_by` and `user_id` keys; `system` when none is present. |
| `actor_type` | `detail.actor_type`; `user` by default. |
| `action_type` | The trailing word of the detail type (`Created`, `Updated`, `Failed`, and for Collections `Recovered`, `Purged`, `Moved`, `Granted` and `Revoked`), lower-cased; `updated` when no known suffix matches. |
| `resource_id` | The first present of `resource_id`, then for a `media-lake.collections` event `collection_id` (a collection's item events also carry the item's `asset_id`), then `asset_id`, `collection_id`, `team_id`, `pipeline_id`, `connector_id`, `index_id`, `user_id` and `id`; empty when none is present. |
| `resource_type` | Mapped from the source, for example `media-lake.assets` to `asset` and `media-lake.collections` to `collection`; `unknown` for an unmapped source. |
| `outcome` | `detail.outcome`; `success` by default. |
| `metadata` | The remaining detail keys. |

### Retry

The `retry_index` worker reads the retry queue in batches of 5. It loads the record from the audit
table and indexes it into the stream the message names: `audit` when the message has no `stream`
key, `activity` when it says so. A message that names any other stream raises an error and is
dead-lettered. A message whose record is missing from the table is logged and acknowledged. An
authorization refusal publishes `FgacDenial` and acknowledges the message. Any other index failure
raises, so the queue redelivers the message until it has been delivered five times in total and then moves
it to the dead-letter queue. The retry indexes only six fields into `audit-logs`: `event_id`, `tenant_id`,
`source`, `detail_type`, `detail` and `timestamp`. A document written by the retry has no `performed_by`,
`severity`, `ingested_at`, `source_region` or `source_account_id`, so the `actor` and `severity` filters
do not match it.

### Cold archive

The `archive_audit_events` worker reads the `audit-archive` queue in batches of up to 1,000
messages, waiting up to 60 seconds to fill a batch. It runs with a reserved concurrency of one,
because an Iceberg table accepts one commit at a time. Each batch becomes one `MERGE` on
`(tenant_id, event_id)`, so a redelivered event updates the same row. A message that is not an
event envelope, has no tenant or event identifier, or contains a value that the `MERGE` cannot
render is returned alone as a batch item failure; the rest of the batch is written. SQS redelivers
the failed message and moves it to the dead-letter queue after 20 deliveries in total. A failed
`MERGE` returns every message of the batch as a failure, and the queue redelivers them the same way.

### Retention

The audit table has no time-to-live setting. The ingest worker sets `expires_at` to the write time
plus the retention days. The `purge_old_events` worker runs once a day, scans the whole table for
items whose `expires_at` is at or before the cutoff (now minus the retention days) and issues one
delete per item. Because the cutoff subtracts the retention days from the current time, a record is
deleted about twice the retention days after it was written (180 days by default). The worker
publishes the `AuditDynamoEventsPurged` metric. The
`audit-logs` index is managed by an index lifecycle policy: it rolls over at the hot age, the
size or the document count, becomes read-only, and is deleted at the retention age. The cold
table is not purged by this service.

### Tenant erasure

The `deprovision_tenant` worker handles two detail types from one rule. It ignores events for the
tenant `default`, which it never erases or verifies, and events without `tenant_id`. It skips a
`TenantDataErased` event that names no `domain`, so that event is neither stored nor counted.

On `TenantDeletionRequested`, the worker applies the erasure mode. In `erase` mode it deletes
every item in the partition `TENANT#<tenant_id>` of the audit table except the tenant's erasure
events (`TenantDeletionRequested`, `TenantDataErased`, `TenantErasureVerified`), which stay as proof
of the wipe, and, where the cold tier is configured, does the same in the cold table. A kept row is
rewritten with no personal data (`backend/src/audit/domain/erasure_records.py`): its `detail` keeps only `tenant_id`,
`tenant_generation`, `event_id`, `at`, `erased_at`, `correlation_id`, `domain`, `action`,
`records_deleted`, `erasure_contract_version`, `verified`, `acked_domains`, `missing_domains` and the
numeric `counts`. `requested_by` and `performed_by` stay only when they start with `system:`, and
are otherwise set to an empty string. Every other field (names, emails, user ids, free text) is
removed. The `ERASURE#<tenant_id>` acknowledgements hold only a domain name and stay. 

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
`retained`, and the number of deleted records. In `erase` mode the worker also deletes the tenant's documents from the OpenSearch `audit-logs-*`
and `activity-logs-*` indices (`backend/src/audit/infra/search_erasure.py`), in the same two passes
(before the ack, and again before `TenantErasureVerified`). It runs a bounded `_delete_by_query` on
the `tenant_id` term (5,000 documents per call, scroll batches of 500 kept for one minute, no `slices`, which the role could not run; a 429 "too many scroll contexts" from other erasures running at once is retried up to 6 times with jittered exponential backoff, a WARNING per retry and an ERROR only when the tries run out), excluding
the three erasure events, then rewrites any of those it finds with the same scrub as the table rows
(`detail` and `metadata` cut to the kept fields, actor, description, resource id, IP and user agent
cleared). The `activity-audit` role already holds `write`, which includes
`indices:data/write/delete/byquery`; no role change was needed. Any OpenSearch failure, a
timed-out call, or documents still counted afterwards raises (the calls never ask for a refresh, which
the role may not run; a document indexed just before the delete is not searchable until the 30-second index refresh, so the delete cannot see it; each non-zero leftover count is followed by a pause of 5 seconds and another delete round, up to 12 times; the rounds log at INFO and only the last failure raises), so no ack goes out. An index the
lifecycle policy has made read-only refuses the delete, so a tenant with documents in such an
index fails the erasure until the write block is lifted.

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
    AUDIT_RECORD ||--o| AUDIT_LOG_DOCUMENT : "is indexed as"
    AUDIT_RECORD ||--o| ACTIVITY_DOCUMENT : "is projected as"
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
        number expires_at
        string source_region
        string source_account_id
    }
    ERASURE_ACK {
        string partition_key PK "ERASURE#tenant_id"
        string SK "ACK#domain"
        string domain
    }
    COLD_ROW {
        string tenant_id
        string event_id
        string event_date
        string detail "canonical JSON text"
    }
```

The diagram shows the two partitions of the audit table and the three projections of an audit
record.

| Store | Contents | Key | Retention |
|---|---|---|---|
| Audit table (DynamoDB, `audit`) | Audit records and erasure acknowledgements | `PK`, `SK` | Records: `expires_at` is the write time plus the retention days; the daily purge deletes a record about twice the retention days after it was written. Acknowledgements: kept. |
| `audit-logs` index (OpenSearch) | One document per event, with `event_id`, `tenant_id`, `source`, `detail_type`, `detail`, `timestamp`, `ingested_at`, `source_region`, `source_account_id`, and when present `performed_by` and `severity`; documents written by the retry carry only the first six | Document identifier `event_id` | Deleted with its index by the lifecycle policy. |
| `activity-logs` index (OpenSearch) | One activity document per event | Document identifier `act-<event_id>` | Deleted with its index by the lifecycle policy. |
| `events` table (S3 Tables, Iceberg) | `tenant_id`, `event_id`, `source`, `detail_type`, `occurred_at`, `event_date`, `source_region`, `source_account_id`, `detail` | Merge key `(tenant_id, event_id)` | Kept until a tenant erasure deletes the tenant's rows. |

`source_region` and `source_account_id` come from `detail.sourceRegion` and `detail.sourceAccountId`
in the audit table and the `audit-logs` index, so they are often null. The cold table takes them from
the envelope `region` and `account`.

The `audit-logs` mapping is strict. It maps `detail` as an object that is stored but not indexed
field by field, so payloads of any shape cannot exhaust the field limit. Only the top-level fields
are searchable. The `activity-logs` mapping treats `metadata` the same way. Each index has one
shard and one replica and refreshes every 30 seconds.

No other backend service reads these stores. The cold table's schema is declared once in
`backend/src/audit/infra/cold_mappings.py` and read by both the stack and the archiver.

## Interfaces

| Interface | Reference |
|---|---|
| HTTP API, `/audit` | [API](api.md) |
| Events published and consumed | [Events](events.md) |
| Components, triggers and stores | [Architecture](architecture.md) |

| Route | Permission |
|---|---|
| `GET /audit` | `activity:list` |
| `GET /audit/<event_id>` | `activity:read` |
| `GET` `/audit/health` | `platform.observability:read` |

The permission table in `backend/src/auth/custom_authorizer/route_permissions.py` is
authoritative. The handlers apply a second rule on top of it: a caller holding
`platform.audit:list` or `platform.audit:read` is a platform caller. A tenant-wide `*:*` grant
does not satisfy a `platform.*` permission, so a tenant administrator is never a platform caller.

Query rules for `GET /audit`:

- A tenant caller is always scoped to the tenant of the request context. A `tenantId` parameter
  is ignored.
- A platform caller who names `tenantId` queries that tenant. A platform caller who passes
  `platformScope` as `1`, `true` or `yes` without `tenantId` queries all tenants. A platform
  caller who passes neither is scoped to the context tenant.
- The filters are `eventType` (exact match on the detail type), `actor` (exact match on
  `performed_by`; `performedBy` is an alias), `severity`, `createdAfter` and `createdBefore`
  (inclusive bounds on `timestamp`), `cursor` and `pageSize`. Every parameter is also accepted in
  snake case.
- Results are sorted by `timestamp`, newest first. The cursor is the `timestamp` of the last hit and
  is applied as `search_after` on that field alone. Every non-empty page returns a cursor, including
  the last, so a client stops on an empty page; events sharing a timestamp can be skipped at a page boundary.
- A search with neither a tenant nor platform scope is refused.

`GET /audit/<event_id>` reads the audit table by `TENANT#<tenant>` and `AUDIT#<event_id>`. A
platform caller may name the owning tenant with `tenantId`, which is the only way to open a record
in another tenant's partition or in the `SYSTEM` partition. A tenant caller reads only the
context tenant. A missing record returns `NOT_FOUND`.

Error codes:

| Code | Status | Condition |
|---|---|---|
| `FORBIDDEN` | 403 | OpenSearch refuses the search with an authorization error, or the caller has neither a tenant nor platform scope; the route also publishes `FgacDenial`. |
| `NOT_FOUND` | 404 | The record does not exist in the caller's scope. |
| `VALIDATION_ERROR` | 400 | `pageSize` is not an integer or is below 1. |

The shared error catalog is in `layers/shared-utilities/python/shared_utilities/exceptions.py`.
Other OpenSearch failures are not caught by the list route.

## Configuration

The deployment configuration section `audit` carries these keys. The section also holds log
retention keys that belong to the platform's infrastructure logging and not to this service.

| Key | Default | Constraint | Effect |
|---|---|---|---|
| `record_retention_days` | 90 | At least 1 | Sets `AUDIT_DYNAMO_RETENTION_DAYS`, which is used twice: as the offset of `expires_at` at write time and as the age subtracted at purge time. A record is deleted about twice this many days after it was written. |
| `index_hot_days` | 90 | At least 1 | Age at which an `audit-logs` index rolls over. |
| `index_retention_days` | 180 | At least 2, and greater than `index_hot_days` | Age at which an `audit-logs` index is deleted. A change applies to indices created after it. |
| `tenant_deletion` | `erase` | `erase` or `retain` | The erasure mode. Sets `AUDIT_ERASURE_MODE`. |

The `activity-logs` lifecycle policy is set in code: rollover at 90 days, 50 GB or 100,000,000
documents, deletion at 180 days.

Environment variables that the stack sets on the functions: `AUDIT_TABLE_NAME`,
`AUDIT_LOGS_WRITE_ALIAS`, `AUDIT_LOGS_READ_ALIAS`, `ACTIVITY_LOGS_WRITE_ALIAS`,
`AUDIT_INDEX_RETRY_QUEUE_URL`, and for the archiver and the erasure worker `COLD_CATALOG`,
`COLD_NAMESPACE`, `COLD_TABLE` and `COLD_WORKGROUP`. An erasure mode that is neither `erase` nor
`retain` is treated as `erase`.

## Dependencies

| Calls | For |
|---|---|
| DynamoDB | The audit table. |
| OpenSearch | The `audit-logs` and `activity-logs` indices, through the activity-audit role. |
| SQS | The ingest, retry and archive queues. |
| S3 Tables, Athena | The cold table: `MERGE` for the archiver, `DELETE` for the erasure worker. |
| EventBridge | Publishing `FgacDenial`, `TenantDataErased` and `TenantErasureVerified`. |
| Systems Manager | The OpenSearch endpoint, the KMS key, the network and the API authorizer, read at deploy time. |

| Called by | For |
|---|---|
| The web application and administrators | `GET /audit` and `GET /audit/<event_id>`. |
| Every service that publishes events | Recording, through the bus. |
| Tenants | `TenantDeletionRequested`, which starts the erasure. |
| Every domain in the expected set | `TenantDataErased`, which feeds the verification. |

## Security and tenancy

- Every audit record key starts with `TENANT#<tenant_id>`, and the search adds a `tenant_id`
  term for every tenant-scoped query.
- Only callers with `platform.audit:list` or `platform.audit:read` can read across tenants or name
  another tenant. A tenant `*:*` grant never confers these.
- The audit table uses a customer-managed KMS key.
- The API, the index worker, the retry worker, the purge worker and the erasure worker run with
  one shared role whose OpenSearch access is index-level fine-grained. An OpenSearch refusal is
  recorded as `FgacDenial` and not retried.
- The archiver has its own role and no OpenSearch access. Access to the cold table is governed by
  IAM and Lake Formation; the table has no object lock.
- Events with the reserved `SYSTEM` tenant are stored like any other and are readable only by
  platform callers.
- The service never erases the tenant `default`.

## Limits

| Limit | Value |
|---|---|
| Page size | Default 20, maximum 100; larger values are clamped |
| Ingest batch | 10 messages, at most 40 concurrent executions |
| Ingest queue deliveries before the dead-letter queue | 3 |
| Retry batch | 5 messages |
| Retry queue deliveries before the dead-letter queue | 5 |
| Archive batch | Up to 1,000 messages or 60 seconds |
| Archive queue deliveries before the dead-letter queue | 20 |
| Archive concurrency | 1 |
| Erasure rule retries | 3 attempts, then a dead-letter queue |
| Audit record retention | About twice `record_retention_days` (180 days by default) |
| `audit-logs` index rollover | At the hot age, 50 GB or 100,000,000 documents |

The ingest and retry queues have a visibility timeout of 360 seconds. The archive queue has one
of six minutes.

## Operations

- Each queue has a dead-letter queue with a depth alarm that notifies the platform alarm topic:
  `audit-ingest`, `audit-index-retry`, `audit-archive` and `audit-deprovision`.
- The purge worker publishes the metric `AuditDynamoEventsPurged`. The erasure worker publishes
  `TenantAuditRecordsErased`, `TenantAuditRecordsRetained` and `TenantErasureVerified`.
- `GET` `/audit/health` checks the audit table and the `audit-logs-read` alias and reports the
  result.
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
