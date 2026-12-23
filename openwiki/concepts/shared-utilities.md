---
type: Platform Concept
title: shared_utilities Layer Surface (Observed)
description: 'The 63-module shared-utilities Lambda layer: API, event, HTTP, tenancy, resilience, registry,
  and satellite helpers.'
status: stable
generated: { by: "kiro", at: "2026-10-22T04:22:19.911Z" }
verified:
- by: process:validate-okf
  at: '2026-09-03T00:00:00+00:00'
- by: process:okf-quality-audit
  at: '2026-09-06T21:36:00+00:00'
- by: process:okf-quality-audit
  at: '2026-09-07T20:01:32+00:00'
sources:
- id: layers-shared-utilities-python-shared-utilities
  title: layers/shared-utilities/python/shared_utilities
  resource: ../../layers/shared-utilities/python/shared_utilities
id: concept-shared-utilities
owners:
- media-platform
resource_refs:
- lambda-layer:shared-utilities
relationships:
- type: relates_to
  target: concept-api-runtime
  evidence: extracted
- type: relates_to
  target: concept-event-driven-architecture
  evidence: extracted
- type: relates_to
  target: concept-tenancy
  evidence: extracted
provenance:
  extracted:
  - 63 top-level modules + 2 subpackages (comments, tams) enumerated with first-docstring purposes on
    2026-09-03.
  - HttpClient explicitly does not sign requests and is Lambda-remaining-time aware (get_remaining_time_in_millis
    at http_client.py:760); it redacts credential-bearing query params in logs.
  - health.py defines the ok/degraded/error/unknown HealthBand vocabulary as pure code; health_gauge publishes
    bands as CloudWatch metrics; health_route serves the per-domain self-test.
  inferred:
  - Module grouping below is organizational judgment; the one-line purposes are the modules' own docstrings.
---

# shared_utilities Layer Surface (Observed)

The `shared-utilities` Lambda layer is the platform's standard library: **63 modules + 5
subpackages** (`media` — provider-neutral media facts; `live_sources`; `webhooks`; `comments` — the subject-agnostic comment engine behind assets' adapter; `tams` —
the TAMS client contract surface watched by `consumers.json`). Detailed anatomy for the API,
persistence and eventing families lives in `concept-api-runtime`,
`concept-persistence-projection-planes` and `concept-event-driven-architecture`; this concept is
the map.

## API boundary
`api_helpers` (envelope), `middleware` (`api_middleware`, allowlisted `request_completed` access
record, X-Ray `handler_request`/`handler_response` metadata), `log_redaction` (credential and
presigned-URL scrubbing installed on every API logger), `trace_capture` (redacted, size-capped
request and response summaries for X-Ray, built on `log_redaction`), `models`
(Internal/Request/Response),
`exceptions` + `exception_handlers` (typed errors), `pagination`, `jwt_claims`,
`request_context` (`get_current_context` source), `origin_verify` (CloudFront `X-Origin-Verify`),
`auth_utils`, `batch_models`.

## Eventing & messaging
`events` (envelope publisher + `publish_realtime` + `publish_ordered_events`, the one path that
writes `event_group_id` and `deduplication_id`), `event_constants` (180 wire names),
`message_parsers` (typed SQS/EventBridge payloads), `sqs_send` ("tenant-stamping SQS send —
the only sanctioned way to enqueue"), `trigger_envelope` ("one shape, every producer"),
`replay_override`, `dlq_events` (pure DLQ-event store semantics).

## Persistence & tenancy
`dynamo_utils` (incl. `floats_to_decimal`), `tenant_keys`, `tenant_guard` (only
`validate_tenant_pk`, a PK check with no production caller; see
[persistence planes](persistence-projection-planes.md)), `s3_utils`, `id_utils`, `string_utils`,
`time_utils`, `enums`.

## Health & observability
`health` (pure ok/degraded/error/unknown band vocabulary + scoring), `health_route` (per-domain
`GET /{domain}/health` deep self-test), `health_gauge` (bands → CloudWatch metrics),
`metrics_gateway` (batched/paged/cached `GetMetricData`), `observability`, `resilience`.

## HTTP & cross-service
`http_client` (843L: retry/backoff, **Lambda-remaining-time-aware** deadlines, **does not sign**;
redacts credential query params in logs), `http_exceptions`, `service_urls` (the ONE URL
resolution), `service_signing` (`sign_platform_request`: the signed identity proof + SigV4
every service-to-service call carries; `identity_proof` mints the proof), `satellite_client`
(signed + circuit breaker for satellite→primary calls), `directory` (mentionable-directory client).

## Release flags
`release_flags` (the deployment-wide on/off switch for a feature that is deleted once released).
`RELEASE_FLAGS` mirrors `contracts/release-flags/flags.json` (a layer test compares them);
`resolve_flags`, `ofrep_body` and `etag_for` are the pure functions the Config routes use;
`ReleaseFlagReader` caches the OFREP answer 60 s (5 s after a failure) and keeps the last good
one; an OpenFeature provider over it answers booleans only, under the domain `release-flags`.
A service calls `configure_release_flags(signed_ofrep_fetch())` once, then
`release_flag_enabled(key)`: the fallback is the catalog default, and a key outside the catalog
raises `KeyError`. The signed read is made as `release-flags-reader`, which every platform role
in a stack that deploys after the API is bound to, so the service names nothing. `openfeature` and `botocore` are imported inside the functions that need them,
so the module imports with the standard library alone. The custom authorizer is bundled alone
and must not import it. Procedure: [Release flags: add, flip, remove](../runbooks/runbook-release-flags.md).

## Authorization & sharing vocabulary
`permissions` (611L shared constants), `system_permission_sets` (651L single source of truth),
`metadata_gate`/`metadata_grants`/`metadata_grants_resolution`, `namespace_governance` (the
metadata namespace rule: the two 422 refusals for a namespace with no block or no usable major,
raised beside `SchemaUnavailableError` 503), `pipeline_grants`,
`resource_ownership`/`resource_registry`/`resource_sharing` (tenant-rooted ownership +
additive sharing), `identity_features` (feature flags).
`collection_access` (pure, stdlib-only decision of a caller's level on a collection from the rows on its path:
inheritance, expiry, tenant-wide cap, deleted ancestors, owner level by team role). The custom authorizer
bundle carries a byte-identical copy; both run `contracts/auth/collection-access.cases.json`.
`authz_projection_reader` (one consistent `GetItem` for a collection's row in the `authz-projection` table and one `BatchGetItem` over its path in chunks of 100, rows in the order `collection_access` takes; a missing row is not found, except that with `collections_table` set each missing row on the path (the collection or an ancestor, at most 5 per decision) is read once, with a strongly consistent `GetItem`, from the Collections table, mapped to the same row shape and flagged `from_fallback` so callers never cache the decision (no fallback for a tenant with a `TENANT_ERASED` marker, or for a row that is missing or deleted there too); a storage error raises `ProjectionUnavailable`; the authorizer bundle carries a byte-identical copy and a guardrail test fails on drift).
`collection_membership` (pure: an asset's or entity's local copy of the collections that hold it, a map from `{collectionId}|{refKey}` to the item's version and presence, from which `collection_ids` is derived; used by the Assets and Entities consumers and indexers).
`document_events` (`DocumentIndexed` and `DocumentDeleted` with `docSeq`, published after every asset and entity search-document write and delete; publishing never raises).
`tenant_settings` (`TenantSettingsReader`: the tenant settings `collections.tenant_wide_grants_enabled` and `api_keys_enabled` from the `settings` map of the tenant's config row, one `GetItem` for both, 60-second per-tenant cache, default on, off when the read fails or the value is not a boolean). The authorizer bundle carries a byte-identical copy; the WebSocket service imports the layer. The Collections service reads the same setting through the Tenants API instead.

## Cost & lifecycle
`cost` ("the only place money arithmetic happens"), `rates`, `budget_guard` (pre-flight spend
brake), `archival` + `cold_store` (hot→cold Iceberg MERGE "in the one order that cannot lose
data"), `update_availability` (the shared newer-version contract). The schema-pointer
projection was deleted with the `SCHEMA_PTR` rows it wrote, which nothing read any more.

Every `cold_store` statement (MERGE, `delete_before`, `delete_where`) that fails with `ICEBERG_COMMIT_ERROR`
(two writers committing to one table) is retried up to 5 attempts with jittered exponential backoff
(base 2 s, cap 20 s), a WARNING per retry; the error raises only when the attempts are used up.
Other failures raise at once.

`cold_store.sql_string_literal` refuses control characters and, by default, backslashes. The
MERGE value renderer (`_sql_value`) passes `allow_backslash=True`: stored JSON text has a
backslash for every quote, newline or non-ASCII character, and a Trino string literal has no
backslash escape, so it is data. Refusing it failed the audit archiver's whole batch for one asset
title with an em dash. Read-side filter values keep the refusal.

`AthenaIcebergColdStore.merge_batch` sends one MERGE when it fits Athena's 262,144-character
`QueryString` limit (`MAX_STATEMENT_BYTES`, counted in UTF-8 bytes) and otherwise halves the
batch until each part fits, one commit per part; a single row that cannot fit raises
`ValueError` unsent. A full 1,000-event audit batch renders past the limit, and before the split
every redelivery of it failed until it dead-lettered. The audit archiver's `_check_renderable`
isolates an event too large for any MERGE to the DLQ alone.

## Remote copy engine (`remote_copy`)
`remote_copy` copies a file from any `ByteSource` (`describe`, `read_range`; no source-specific code) into S3 across
short Lambda runs. `copy_to_s3` plans one `PutObject` below one part, else multipart with 128 MiB parts (raised to fit
10,000 parts, capped at 5 GiB; 1 TiB is 8,192 parts), runs N slices at once (default 8, about N x part size of RAM) and
stops new slices 5 minutes before the caller's remaining time. `DynamoCopyLedger` keeps one row per copy under the
caller's partition key and `COPY#` sort prefix; claims and part completion are conditional writes so runs can work one
file side by side, and the row gets a TTL when the copy ends. Part and total sizes are always checked. A source
checksum (`SourceObject.checksum`, a `Checksum(algorithm, value)` of `sha1`, `md5` or `crc32c`) is matched by an in-order
hash when one run did every part, else by one read-back of the object. `sha1` and `md5` are matched for files under
5 GiB (or with `deep_verify`); `crc32c` at every size. A changed source version aborts the upload.

## Platform plumbing
`config_utils`, `resource_naming` (674L), `custom_tags` + `queue_tags` (runtime-resource
discovery), `runtime_registry`, `resource_sweeper` (975L teardown), `system_identity`.

## TAMS and live sources (live-source renditions, shared shapes)
`tams` adds `list_flow_definitions(source_id=)` (whole Flow documents from one store flow-list request,
which a real store answers with everything its by-id flow read returns except `timerange`) and
`get_flow(…, include_timerange=)`; `TamsFlowDefinition` carries `read_only`, `status`,
`metadata_version`, `created`, `metadata_updated` and `timerange`. `tams.renditions.read_snapshot`
is the complete snapshot read and mapping (roots, the walk, the ladder rule, components,
entries, the playing choice, purposes, the row count): it raises `SnapshotError` (`limit`,
`incomplete`, `not_found`) instead of returning a partial snapshot, 12 requests on the
reference store. `tams.derived_source` is the by-reference write of a derived asset's own
store Source (ported from the TAMS connector 1.0.0's cut store with `medialake.derived_*` and
`medialake.role: derived` tags; the same UUIDv5 ids; 4 posts of 25 segments per run) and
`created_by_this_deployment`. `tams.rendition_fixtures` builds fake stores for the five
topologies. `media.declared_content` is the declared-content table (a declared label, never a
channel position, sets `content`). `live_sources.derivation` gains the derived-range names
`ranges_through`, `ranges_meeting`, `range_label`, `DerivedRange` and `MAX_RANGES_PER_RUN`
over the same arithmetic; the cut names stay for the released connector versions.

## Reading rule

Many modules self-describe as "the ONE/only" implementation of their concern — that uniqueness is
a design intent, not a measured fact (`tenant_guard.validate_tenant_pk` is an example of intent and
adoption diverging). When
citing this layer, cite the module and verify its adoption, not just its docstring.

## Related

* relates to [API Runtime Contract (Observed)](api-runtime.md)
* relates to [Service Communication Architecture (Observed State)](event-driven-architecture.md)
* relates to [Tenant Scoping and Shared System Partitions](tenancy.md)

## How to apply — the canonical import surface (verified)

The five imports nearly every route file uses (verified across `api/routes/*`):

```python
from shared_utilities import (
    get_current_context,   # tenant_id / user_id / correlation context
    json_response,         # {data, meta} envelope + snake->camel at the boundary
    parse_request_body,    # Pydantic validation of the camelCase body
)
from shared_utilities.events import publish_event
from shared_utilities.exceptions import NotFoundError, ValidationError  # typed -> error envelope
```

Outbound HTTP goes through `HttpClient` (unsigned, Lambda-deadline-aware). A call to the
platform API is signed with `service_signing.sign_platform_request`, which adds the identity
proof the custom authorizer verifies. Runtime-created AWS resources must register via
`RuntimeResourceRegistry` (see AGENTS.md — CI-enforced).
