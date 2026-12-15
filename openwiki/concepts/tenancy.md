---
type: Platform Concept
title: Tenant Scoping and Shared System Partitions
description: Tenant-scoped keys, request context, shared system partitions, and current enforcement gaps.
status: stable
generated:
  by: agent/kiro
  at: '2026-09-07T20:01:32+00:00'
verified:
- by: process:validate-okf
  at: '2026-09-02T00:00:00+00:00'
- by: process:okf-quality-audit
  at: '2026-09-06T21:36:00+00:00'
- by: process:okf-quality-audit
  at: '2026-09-07T20:01:32+00:00'
sources:
- id: layers-shared-utilities-python-shared-utilities-tenant-keys-
  title: layers/shared-utilities/python/shared_utilities/tenant_keys.py
  resource: ../../layers/shared-utilities/python/shared_utilities/tenant_keys.py
- id: layers-shared-utilities-python-shared-utilities-tenant-guard
  title: layers/shared-utilities/python/shared_utilities/tenant_guard.py
  resource: ../../layers/shared-utilities/python/shared_utilities/tenant_guard.py
- id: layers-shared-utilities-python-shared-utilities-request-cont
  title: layers/shared-utilities/python/shared_utilities/request_context.py
  resource: ../../layers/shared-utilities/python/shared_utilities/request_context.py
- id: backend-src-schema-infra-constants-py
  title: backend/src/schema/infra/constants.py
  resource: ../../backend/src/schema/infra/constants.py
- id: backend-src-nodes-infra-preset-repository-py
  title: backend/src/nodes/infra/preset_repository.py
  resource: ../../backend/src/nodes/infra/preset_repository.py
id: concept-tenancy
owners:
- media-platform
- platform-architecture
provenance:
  extracted:
  - tenant_keys.py constructs tenant-prefixed keys for teams, users, permission sets, API keys and related
    records and rejects empty tenant IDs.
  - get_current_context is an export alias for request_context.get_request_context.
  - 'Shared platform partitions exist: SYSTEM#SCHEMAS (schema catalog) and SYSTEM#NODES (system node catalog/presets).'
  - Many repositories use TENANT# prefixes, but the codebase also contains non-tenant/system and resource-specific
    partition patterns.
  inferred: []
---

# Tenant Scoping and Shared System Partitions

Tenant-scoped records commonly use keys beginning with `TENANT#`, and shared helpers enforce this
for teams, users, permission sets, API keys and related records. Request handlers can obtain the
middleware-populated context through `get_current_context` (an alias of
`request_context.get_request_context`).

It is **not true** that every DynamoDB item has a partition key exactly equal to
`TENANT#{tenantId}`:

- Many keys append resource segments, such as `TENANT#{tenant}#TEAM#{team}`.
- Shared platform catalogs intentionally use `SYSTEM#SCHEMAS` and `SYSTEM#NODES`.
- Tables use additional resource/index key forms (`ASSET#`, `PIPELINE#`, `EXEC#`, `STATUS#`, etc.)
  according to their access patterns.

The correct invariant must be evaluated per table/repository: tenant-owned data must carry an
enforced tenant boundary in its primary/index keys or repository conditions; platform/system
catalogs need explicit authorization and IAM fences. A prefix count alone does not prove isolation.

Workers legitimately obtain tenant identity from validated event/queue payloads; the request
context rule applies to HTTP request handling, not every invocation shape.

## Tenant erasure domains (verified 2026-11-20)

Tenant deletion is confirmed per domain: each domain's erasure subscriber handles
`TenantDeletionRequested` and acks with `TenantDataErased` naming its domain, and the audit
service's verification waits for every name in `EXPECTED_ERASURE_DOMAINS`
(`backend/src/audit/domain/erasure_verification.py`): `tenants`, `users`, `teams`,
`collections`, `audit`, `entities`, `agents`, `templates`, `me`, `pipeline-state`, `indexes`,
`assets`, `connectors`, `notifications`, `authz-projection`, `search-saved-matches`,
`permissions` and `config`.

Failure and re-run. A worker that fails after its retries leaves its event in an alarmed
dead-letter queue: the queue-fed workers through their own queue, the direct EventBridge targets
(audit, users, teams, templates, pipeline-state, entities and the content-index router) through
the Lambda on-failure destination, because the rule target's DLQ only catches a failed delivery.
A worker whose ack the bus did not accept fails its invocation too. A tenant deleted but never
verified is re-run with `POST /tenants/{id}/erasure/redrive` (platform authority
`platform.tenants:delete`, audited, 409 while the tenant row exists, never the `default` tenant),
which publishes `TenantDeletionRequested` again; each domain's erasure is idempotent. Steps:
[Runbook: tenant erasure did not finish](../runbooks/runbook-tenant-erasure-stuck.md).

`audit` also deletes the tenant's documents in the OpenSearch `audit-logs` and `activity-logs`
indexes (kept erasure events are rewritten with no personal data); see
[Audit](../domains/audit/overview.md#tenant-erasure).

`collections` is acked by the Collections erasure sweeper. A tenant has no single Collections
partition, so the sweeper walks the data it can name in checkpointed phases (the hierarchy from the
root, the types, the favorites, then the tenant's documents in both Collections indexes, then the tenant's `tenant/<id>/` folder in the Display bucket, deleted at once), and
acks with the totals once nothing is left. `authz-projection` is acked by the Auth worker that
deletes the tenant's rows of the `authz-projection` table through its `TenantIndex`. That worker writes an erased marker first, so a
late `CollectionAccessChanged` event cannot recreate a row after the erasure. Details:
[Collections](../domains/collections/overview.md) and [Auth events](../domains/auth/events.md#tenant-erasure).

`search-saved-matches` is acked by the Search worker that deletes the tenant's partition of the
`search-saved-matches` and `search-saved-match-state` tables and its `saved-matches_{tenant}`
percolator index. The same worker erases the tenant's rows in the `search-config` table (search
profiles, binding projections, providers and their registry records). Details:
[Search saved matches](../domains/search/saved-matches.md#tenant-erasure).

Each domain erases the rows it writes, and no table is left to a domain that does not own it:

- `permissions` (`backend/src/permissions/workers/tenant_erasure/handler.py`) erases the
  permission sets, role and team assignments and resolved permissions in the `permissions` table.
- `config` (`backend/src/config/workers/tenant_erasure/handler.py`) erases the tenant's rows in the
  `config` table: settings and policies, collection types, search profiles and binding
  projections. The `indexes` reconciler deletes the vectors content-index row
  (`CONTENTINDEX#vectors`), which sits outside the tenant's partitions.

The last three keep tenant data in tables that have no tenant index, so each worker sweeps its
tables by key prefix with `shared_utilities.tenant_erasure`: it reads a page, deletes the rows
whose `PK` is `TENANT#{t}` or starts with `TENANT#{t}#`, and saves its position in a
`TENANTERASURE#{t}` checkpoint row. When the invocation runs short of time it queues the same
event again and the next invocation resumes from the saved position. Each ack is published only
after everything is deleted, and a bus that does not accept it fails the record, which retries and
then dead-letters.

- `assets` (`backend/src/assets/workers/tenant_erasure/handler.py`) erases the tenant's rows in the
  assets, duplicate-review and download-jobs tables, and the files Media Lake itself keeps for the
  tenant: the derived bucket's `tenant/{t}/` and the downloads bucket's `tenants/{t}/downloads/`.
  A connector bucket belongs to the customer and is never listed or deleted from. The asset and
  segment search documents live in the per-tenant content indexes that `indexes` deletes. The
  sweep deletes the `SEQ` rows (`asset_seq`) with the rest. An index event that arrives for an
  asset with no rows deletes the sequence it just allocated (whatever its value, since
  overlapping events push it past 1). A row written just before the asset rows went can sit
  behind the sweep's position, so after the first sweep of the assets table has finished the
  worker sweeps it a second time before it acks; from then on no asset row exists and every late
  allocation deletes itself. A storage root (`TENANT#t#ROOT#c` / `ROOT`) is written by the root
  projection in one transaction that checks both the erasure marker and a tombstone
  (`TENANTERASURE#t` / `ERASED`, kept 24 hours by the table's TTL) are absent, so a connector event
  from a sync still running when the erasure began, or one that reaches the assets domain after the
  erasure has finished and the marker is gone, cannot leave a root behind; one written before the
  marker is removed by the sweeps. The tombstone is outside every tenant prefix, so no sweep takes it. The Entities indexer does the same for an entity with no `CORE` row; it runs on its own role (`entities-indexer-role`), the only Entities worker role that may delete an entity row, so the relay role, which is shared, never can.
- `connectors` (`backend/src/connectors/api/tenant_erasure_worker.py`) runs the teardown that
  `DELETE /connectors/{id}` runs (`teardown_connector_runtime`) for every connector of the tenant,
  then deletes the connector rows, the storage registries, the human-review rows and the
  connector's `connector-sync-jobs` rows (found through the table's connector index, the job row
  with its failure and run rows). The worker shares the API role, which only queues work and
  updates job rows, so the sync-job delete runs in its own function
  (`backend/src/connectors/api/sync_job_eraser.py`) on its own role. A resource
  the teardown could not delete fails the record instead of being acknowledged. A sync still
  running is ended first: the eraser cancels it and its S3 Batch job and deletes its per-sync
  intake Lambda, which would otherwise keep its reserved concurrency and block later syncs in
  the account (see `domains/connectors/sync.md`).
- `notifications` (`backend/src/notifications/tenant_erasure_handler.py`) erases the `NOTIF`,
  `CLAIM`, `PREF` and `SUB` rows of every user of the tenant.

Every ack goes through `shared_utilities.events`, which publishes to the EventsV2 bus audit
listens on. The agents worker did not (it called the classic bus directly), so its ack never
reached audit; `backend/tests/guardrails/test_no_raw_put_events.py` now fails a worker that calls
`put_events(Entries=...)` itself.

`pipeline-state` is acked by `backend/src/pipelines/workers/pipeline_state_erasure/handler.py`
after it deletes every trigger and state row of every pipeline the tenant had (deleted ones
included) and the `pipeline-state/{tenant}/` overflow objects, then confirms with a
tenant-filtered leftover pass. That table keys rows by `TENANT#{t}#PIPE#{p}#…`, and pipeline roles
are fenced to their own partitions with `dynamodb:LeadingKeys`, so the tenant boundary there is
an IAM fact rather than a repository convention. Details: `openwiki/domains/pipelines/overview.md`.
