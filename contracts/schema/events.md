# Schema Service V2 — event catalog

The machine-readable contracts are in
`contracts/events/*.schema.json` with golden fixtures in
`contracts/events/fixtures/`, registered in `contracts/tests/conftest.py` and
gated by `contracts/tests/test_schema_validation.py` (family-wide properties) and
`contracts/tests/test_schema_events.py` (the schema-specific guarantees).

## The rule that shapes every row

**Ordering and idempotency fields are `required`, never optional.** An optional
ordering field is one a producer will omit, and then no consumer can be idempotent
under at-least-once, unordered delivery. The compilation cache, the composition
rebuild, the mapping fan-out and tenant provisioning each depend on a specific
field being present, so `test_ordering_field_is_required`
asserts required-ness *and* a negative case proving the event is rejected without
it.

## Catalog

| Event | Source | Producer | Consumers | Orders on | Idempotency key |
| ----- | ------ | -------- | --------- | --------- | --------------- |
| `BlockVersionPublished` | `media-lake.schema` | publish route (`draft→active`) | compiled-artifact caches; content-index reconciler | `content_hash` | `(block_id, major)` |
| `BlockVersionDeprecated` | `media-lake.schema` | deprecate route | mount-authoring caches | — (terminal per major) | `(block_id, major)` |
| `BlockVersionArchived` | `media-lake.schema` | archive route | resolution caches | — | `(block_id, major)` |
| `SchemaProfileUpdated` | `media-lake.schema` | profile/mount writes | compilation cache (D23.4) | **`revision`** | `(profile_id, revision)` |
| `PathRemovalRequested` | `media-lake.schema` | `DELETE /schemas/profiles/{profileId}/mounts/{mountId}` (202) | schema `path_removal` worker (records the plan); content-index reconciler (path withdrawal, Phase D) | **`profile_revision`** | `(profile_id, mount_id, profile_revision)` |
| `AssetReclassified` | `media-lake.assets` | `PATCH /assets/{assetId}/classification` | search reprojection | **`classification_revision`** | `(asset_id, classification_revision)` |
| `TenantCreated` | `media-lake.tenants` | `POST /tenants` | permissions provisioning; **search index provisioning (8.2)** | **`tenant_generation`** | `(tenant_id, tenant_generation)` |
| `TenantDeletionRequested` | `media-lake.tenants` | tenant delete route | users, audit, **search index deprovisioning (8.3)** | **`tenant_generation`** | `(tenant_id, tenant_generation)` |

### Promised and dropped

Four schema-side promises were never built and were dropped rather than kept as
dead modules (spec schema-single-version, D-15): per-mount advance/hold verdicts
on publish (`mount_advance`; the `mountVerdicts` response field is gone),
schema-side reclassification and the composition rebuild it would have driven
(`reclassification`), retained-metadata activation states (`retained_metadata`)
and search-plane promotion (`search_promotion`). No event in this catalog carries
them. The co-occurrence check (`SCHEMA-051`) and mount path removal
(`PathRemovalRequested`) were built.

## Consumer obligations, uniform across the family

1. **Compare-and-set on the ordering field.** Rebuild only if the incoming value
   is greater than the one already applied. This makes the consumer idempotent
   *by construction* rather than by assertion.
2. **Drop, log and meter a stale event — never apply it.** Applies to the
   reversed reclassify pair, the late probe, and the delayed
   `TenantCreated` after a deletion. A stale-drop counter with a
   non-zero rate is a signal, not noise.
3. **Dedup on the idempotency key** above, plus `event_id` where a producer
   mints one.
4. **Retry with backoff, then DLQ.** No consumer swallows a failure: partial
   application with no record is the failure mode that surfaces only as missing
   search results.
5. **Tolerate unknown fields.** Every schema is open content; a producer adding a
   field must not break a consumer. `test_fixtures_exercise_open_content` proves
   each golden fixture actually carries one.

## Metrics and alarms these imply

Named here so they are owned rather than assumed: reclassification lag and
failure rate; **stale-event drops** (per event type); composition-revision
mismatch; fan-out convergence and **held tenants**; missing index or alias;
tenant lifecycle DLQ depth; and the probe format-disagreement counter whose
target rate is zero.

## Notes on the catalog

### 1. `TenantDeletionRequested`, not `TenantDeleted`, drives search-index deprovisioning

`TenantDeletionRequested` is the **cascade-erasure contract**.
`backend/src/tenants/api/routes/manage_tenants.py` publishes it, and every domain
holding tenant-scoped data subscribes with retry + DLQ, for example
`users/workers/deprovision_tenant/` and `audit/workers/deprovision_tenant/`
(EventBridge rules in `infra/stacks/users_service_stack.py` and
`infra/stacks/audit_service_stack.py`), plus an erasure-verification path
(`audit/domain/erasure_verification.py`) and a `TenantDataErased` completion
event. Search-index deprovisioning joins the same cascade
(`infra/stacks/search_service_stack.py`), for three reasons:

- it is published **first**. `TenantDeleted` is emitted on the following line and
  signals *completion*, so hanging deprovisioning off it would mean acting after
  the tenant record is already gone;
- it is the pattern every other tenant-scoped domain uses, including the DLQ and
  verification wiring;
- it participates in erasure verification, which a bespoke `TenantDeleted`
  consumer would not.

### 2. There are two `TenantCreated` / `TenantDeleted` definitions, and one is dead

| Definition | Source | Published by |
| ---------- | ------ | ------------ |
| `backend/src/tenants/domain/events.py` | `media-lake.tenants` | **yes** — `manage_tenants.py` |
| `backend/src/config/domain/events.py` | `media-lake.config` | **no** — nothing publishes it |

An EventBridge rule filters on `source`, so a consumer bound to
`media-lake.config` would **silently never fire**. The catalog pins
`media-lake.tenants`, and `test_source_is_pinned_by_const` enforces it. The
config-domain duplicates are dead code.

### 3. The reclassify route is `PATCH /assets/{assetId}/classification`

The shipped route is `@app.patch("/assets/<asset_id>/classification")`
(`backend/src/assets/api/routes/reclassify_asset.py`), not
`POST /assets/{id}/reclassify`. The write is conditional on `updated_at`, so
concurrent reclassifications cannot clobber each other at the DynamoDB level.
`AssetReclassified` additionally carries the monotonic `classification_revision`,
so the asynchronous composition consumer can order and deduplicate the events.

## What changed in the shared defs

`contracts/events/common.defs.schema.json`:

- **`metadataGrain` lost `observation`.** The legacy `VALID_GRAINS` (deleted with
  the legacy schema model) had been `{whole, representation, segment}` for some
  time (`is_output_contract` replaced it), nothing emits the value and no
  fixture used it, so the contract was simply looser than the code. The def stays for the V1 instance-metadata
  events until Epic 12.6 flips their emitters to the split.
- **Seven V2 defs added:** `blockPlane`, `mountPosition`, `blockNamespace`,
  `blockMajor`, `contentHash`, `revision`, `tenantGeneration` —
  so the monotonic and gating semantics are stated once instead of re-described
  per event.
