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
(`backend/src/audit/domain/erasure_verification.py`): `tenants`, `users`, `teams`, `resources`,
`audit`, `entities`, `agents`, `templates`, `me` and `pipeline-state`.

`pipeline-state` is acked by `backend/src/pipelines/workers/pipeline_state_erasure/handler.py`
after it deletes every trigger and state row of every pipeline the tenant had (deleted ones
included) and the `pipeline-state/{tenant}/` overflow objects, then confirms with a
tenant-filtered leftover pass. That table keys rows by `TENANT#{t}#PIPE#{p}#…`, and pipeline roles
are fenced to their own partitions with `dynamodb:LeadingKeys`, so the tenant boundary there is
an IAM fact rather than a repository convention. Details: `openwiki/domains/pipelines/overview.md`.
