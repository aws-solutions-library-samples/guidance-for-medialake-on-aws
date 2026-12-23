---
type: Domain Topic
title: Entities writes, links and batches
description: How entity writes are validated, committed and made idempotent, including create, update, typed links, the primary asset, the batch API and pipeline write authority.
status: draft
owners:
- media-platform
sources:
- id: entity-writes
  title: backend/src/entities/infra/entity_writes.py
  resource: ../../../backend/src/entities/infra/entity_writes.py
- id: entities-repositories
  title: backend/src/entities/infra/repositories.py
  resource: ../../../backend/src/entities/infra/repositories.py
- id: idempotency
  title: backend/src/entities/infra/idempotency.py
  resource: ../../../backend/src/entities/infra/idempotency.py
- id: batch-route
  title: backend/src/entities/api/routes/batch.py
  resource: ../../../backend/src/entities/api/routes/batch.py
- id: batch-plan
  title: backend/src/entities/domain/batch_plan.py
  resource: ../../../backend/src/entities/domain/batch_plan.py
- id: operations
  title: backend/src/entities/domain/operations.py
  resource: ../../../backend/src/entities/domain/operations.py
- id: create-entity
  title: backend/src/entities/api/routes/create_entity.py
  resource: ../../../backend/src/entities/api/routes/create_entity.py
- id: update-entity
  title: backend/src/entities/api/routes/update_entity.py
  resource: ../../../backend/src/entities/api/routes/update_entity.py
- id: relationship-linker
  title: backend/src/entities/api/routes/relationship_linker.py
  resource: ../../../backend/src/entities/api/routes/relationship_linker.py
- id: relationships-domain
  title: backend/src/entities/domain/relationships.py
  resource: ../../../backend/src/entities/domain/relationships.py
- id: relationship-identity
  title: backend/src/entities/domain/relationship_identity.py
  resource: ../../../backend/src/entities/domain/relationship_identity.py
- id: link-authority
  title: backend/src/entities/domain/link_authority.py
  resource: ../../../backend/src/entities/domain/link_authority.py
- id: primary-asset-domain
  title: backend/src/entities/domain/primary_asset.py
  resource: ../../../backend/src/entities/domain/primary_asset.py
- id: provenance-route-helper
  title: backend/src/entities/api/routes/_provenance.py
  resource: ../../../backend/src/entities/api/routes/_provenance.py
- id: execution-verifier
  title: backend/src/entities/infra/execution_verifier.py
  resource: ../../../backend/src/entities/infra/execution_verifier.py
- id: entity-batch-client
  title: layers/node-middleware-python/python/medialake_node_core/entity_batch.py
  resource: ../../../layers/node-middleware-python/python/medialake_node_core/entity_batch.py
- id: generation-attribution
  title: layers/shared-utilities/python/shared_utilities/generation_attribution.py
  resource: ../../../layers/shared-utilities/python/shared_utilities/generation_attribution.py
---

# Entities writes, links and batches

## Overview

Every entity write is one DynamoDB transaction. The transaction holds the change, a `CORE#V#`
snapshot when `CORE` changes, a lifecycle check on each entity it touches, and an Activity row
per affected entity with the operation's domain events. Single routes and the batch API share the
same `apply_*` functions, so a write behaves the same either way.

## Rules and behaviour

### Transactions

`infra/entity_writes.py` builds and sends every transaction.

- A transaction is refused before sending when it holds more than 100 items, exceeds 4 MB, or names
  an item twice (`TRANSACTION_TOO_LARGE`, 413).
- A lost race (`TransactionConflict` with no failed condition) is retried up to five attempts with
  full jitter. The sleep ceilings are 50, 100, 200 and 400 milliseconds. After the last attempt
  the write fails with the retryable `CONFLICT_RETRY` (503).
- Each entity in the transaction has a lifecycle check, so a write against an entity in the wrong
  state fails as a whole. The modes are `LIVE`, `REMOVABLE` (link and match-exclusion removal; it
  excludes merged entities), `NOT_PURGING` (trashing and the erasure claim: active, in Trash or a
  merged loser), `DELETED`, `PURGING` and `ANY`. The failed check names the state:
  `ENTITY_TRASHED`, `ENTITY_PURGING`, `ENTITY_MERGED` or `NOT_FOUND`.
- `PATCH` takes an optional `expectedVersion`, the `coreVersion` the client last read. A stale
  version is `VERSION_CONFLICT` (409). Entity responses carry `coreVersion`.
- A write that would exceed 256 KB for a metadata version, or 32 metadata namespaces, fails with
  `ENTITY_TOO_LARGE` (413).

### Create

`POST /entities` takes `entityTypeId` (1 to 100 characters) and `name` (1 to 500) and optionally
`aliases`, `externalIds`, `metadata`, `identityKind`, `mintKey`, `producedBy` and an inline
`relationships` list. The request refuses unknown properties. `lifecycleState`,
`verificationState` and `mergedInto` are named in the request model only so that the refusal can
tell the caller which route sets them.

- The service derives `lifecycleState` and sets `verificationState` to `unverified`. See
  [lifecycle](lifecycle.md).
- `metadata` at create is stored without schema validation. Each namespace becomes production
  version 1 in the creating transaction.
- Inline `relationships` are validated before the entity is written. The new entity is the source
  of each link. A bad link fails the whole request and creates nothing.
- A `mintKey` derives the entity id, so a second create with the same key collides on the
  conditional write. It returns the existing entity with 200 (in a batch, `existed: true`) and
  publishes no event. When that entity is merged, the response is the survivor with `resolvedFrom`
  set to the merged id. If the chain cannot be followed to a readable survivor, the merged entity
  is returned. Pipelines use identity keys (`identity:v1:{type}:...`) so that parallel and retried
  steps create one entity per identity.

### Update

`PATCH /entities/{id}` changes `name`, `aliases`, `externalIds` and `entityTypeId`. It refuses
`metadata` and every identity field and names the route to use instead. Metadata changes go
through `PATCH /entities/{id}/metadata` (see [metadata](metadata.md)). Unchanged values re-sent
through `PATCH` write a revision with no changed fields.

### Typed links

`POST /entities/{id}/relationships` creates a link with the path entity as source. `POST
/entities/assets/{assetId}/relationships` creates a link with an asset as source. Both need
`entities:link`, and the same checks run for the inline links of a create.

1. The relationship type is resolved from the `RELTYPE#` catalog (tenant and `SYSTEM` partitions);
   an unknown or unpublished type is 404.
2. The target entity must exist and not be in Trash.
3. The contract is enforced. Endpoint types must be allowed (`SCHEMA-023`, 422). A contract can
   also narrow an endpoint by the value of a governed field. A self-link is refused unless the
   contract allows circular links (`SCHEMA-023`). Cardinality limits the links of a type on the
   source or the target (`SCHEMA-024`, 422). An asset can be a source only when the type lists
   `asset` in its source types. The route does not check that the asset exists, because
   cross-domain reads go through events only, so a made-up asset id creates an orphan row scoped to
   the tenant.
4. The link's metadata keys and values are checked against the type's declared fields
   (`ENT_EDGE_METADATA_INVALID`, 422). A key the type does not declare is refused unless it is a
   platform key (the time anchors, the open-identity keys, `live`, `confidence`,
   `evidenceModality`), so a typo such as `rol` for `role` is an error and not a stored extra.
5. A copy of the link is written in each endpoint partition, with `RelationshipCreated` (or
   `AssetRelationshipCreated`).

The relationship id is derived from the tenant, type, source, target and the time and position
anchors in the link's metadata (`startDate`, `endDate`, `startTime`, `endTime`). Writing the same link twice addresses
the same row, and the conditional put makes the second write a no-op. Two links between the same
pair with different anchors stay separate.

A link change needs link authority on both endpoints (`domain/link_authority.py`). Authority is the
tenant-wide `entities:link` permission, checked once per endpoint. A denial names only the entity
the caller addressed. `DELETE /entities/{id}/relationships/{relationshipId}` removes a link from the
source side and publishes `RelationshipDeleted`.

`GET /entities/{id}/relationships` lists the links of the entity in both directions, including the
links of entities merged into it.

### Primary asset

An entity's `primary_asset_id` names the linked asset that represents it.

- The first asset link sets it, with a conditional write, so two concurrent links cannot both win.
  A `person` is the exception: automation never picks a primary for it, because a linked asset
  nobody chose is a programme frame and not a portrait. Only `PUT` sets it, and when the chosen
  asset is unlinked, trashed or purged the primary clears instead of being promoted.
- Unlinking the primary promotes the oldest remaining asset link, ordered by `(created_at,
  relationship_id)`. With no remaining link, the primary clears.
- Trashing or purging the primary asset promotes the oldest remaining live link. The read-plane
  projector does this on the assets domain's trash and purge events. A later restore refills a
  cleared slot.
- `PUT /entities/{id}/primary-asset` with `assetId` replaces the pick. The asset must be linked to
  the entity (400 otherwise), and the entity must exist. Automation fills only an absent primary,
  or repoints one whose asset was just unlinked, trashed or purged. A manual pick is kept.
- The route commits `EntityUpdated`, so the search document carries the new `primary_asset_id`.

### Batch API

`POST /entities/batch` takes `{batchId?, run?, operations: [{ref, type, payload, idempotencyKey?}]}`.
It needs `entities:update` at the edge, and each operation needs the permission of its single
route.

| Operation | Single route it mirrors | Permission | Needs `expectedVersion` |
|---|---|---|---|
| `create` | `POST /entities` | `entities:create` | No |
| `updateCore` | `PATCH /entities/{id}` | `entities:update` | Yes |
| `addRelationship` | `POST /entities/{id}/relationships` | `entities:link` | No |
| `removeRelationship` | `DELETE /entities/{id}/relationships/{id}` | `entities:link` | No |
| `addAssetRelationship` | `POST /entities/assets/{id}/relationships` | `entities:link` | No |
| `setPrimaryAsset` | `PUT /entities/{id}/primary-asset` | `entities:update` | Yes |
| `addEvidence` | `POST /entities/{id}/evidence` | `entities.evidence:attach` | No |
| `removeEvidence` | `DELETE /entities/{id}/evidence/{modality}/{key}` | `entities.evidence:remove` | No |
| `writeMetadata` | `PATCH /entities/{id}/metadata` | `entities:update` | No |

- **Envelope.** At most 100 operations and 1 MB. `domain/batch_plan.py` refuses a bad envelope as a
  whole: an unknown operation, a duplicate `ref`, a forward or unknown `$ref`, or a missing
  `expectedVersion` on a versioned operation. A `{"$ref": "r"}` value stands for the entity that
  the earlier `create` named `r` made.
- **Run.** `run` is verified before any operation. If it does not verify, nothing runs. Every write
  carries the verified run, `batch_id`, `batch_sequence` and the operation's idempotency claim. A
  `RUN#{batchId}` copy per touched entity is written with `if_not_exists`, so a later write cannot
  overwrite the first one's provenance.
- **Order.** Operations run one after another in request order, which also makes Activity order
  equal request order. Results are in request order.
- **Idempotency.** The key defaults to `{batchId}:{ref}` and has 1 to 200 characters. The record
  lives in `entities-control` (tenant, actor and key hashed, 16 shards, 24-hour `ttl`) and commits
  in the operation's own transaction. The same input replays without writing. Different input is
  `IDEMPOTENCY_MISMATCH` (409).
- **Versions.** A later versioned operation on an entity adds the core changes the batch already
  applied to it, including a primary asset that the batch's asset links filled. After a rejected
  core change, later versioned operations on that entity are `DEPENDENCY_FAILED`.
- **Budget.** No operation starts after 20 seconds. The rest are `notAttempted`.
- **Status.** Any accepted envelope answers 200 with per-operation outcomes. Envelope and
  authorization failures use their normal status codes.

The batch emits the metric `BatchRejectionsByCode`. The alarm on the share of rejected operations
uses `entities.alarms.batch_rejected_percent` (25 by default). The metric `EntitySizeRefusals`
counts `ENTITY_TOO_LARGE` answers from every route.

### Write authority and provenance

- Each write is stamped by `stamp_for_write` through `routes/_provenance.py`. The stamp names the
  principal, the origin and, for pipeline writes, the run.
- A claimed run is verified against the Pipelines service (`GET /v1/pipelines/node-runs/{id}/verification`,
  SigV4). A verification failure of any kind yields an unverified result and is never an error. Verified results are
  cached for the container; unverified results are not, and transient failures are retried within one
  call.
- An unverified run id is kept as `unverifiedNodeRunId`, carries no prompt or model contributions,
  and the lineage projector skips it (`provenance_verified: false`).
- Pipeline authority, which skips the caller's namespace write grant, needs a verified run and a
  principal type of `service`. This applies to `write_location` and to the metadata system envelope.
- Node SDKs forward a closed `generatedBy` block (prompt id, version and alias, provider, model,
  invocation id, hops, source step). Entity system writes store it on the version and put
  `execution_id` and `generated_by` on the metadata events. Fields are bounded (256 characters,
  `prompt_version` at least 1, `hops` at least 0), and a block without a run id is dropped.
- Pipeline nodes write entities through one client, `EntityBatchClient`. `collect-entities` and
  `materialize-entity-graph` use it, and `build-asset-relationship` sends `producedBy`. A rejection
  that carries an input code raises `EntityBatchFailed`. Rejections that are all service failures
  (`INTERNAL_ERROR`, `CONFLICT_RETRY`) raise `EntityBatchRetryable`, so the step is retried with the
  same idempotency keys. Operations still not attempted raise `EntityBatchIncomplete`.

### Core versions

`GET /entities/{id}/versions` lists the entity's core snapshots, newest first. `GET
/entities/{id}/versions/diff?from={n}&to={n}` returns the field differences between two snapshots.
Core versions never include metadata. Both need `entities:read`.

## Interfaces

| Route | Permission |
|---|---|
| `POST /entities` | `entities:create` |
| `PATCH /entities/{id}` | `entities:update` |
| `POST /entities/batch` | `entities:update` |
| `POST /entities/{id}/relationships`, `DELETE /entities/{id}/relationships/{relationshipId}` | `entities:link` |
| `GET /entities/{id}/relationships` | `entities:read` |
| `POST /entities/assets/{assetId}/relationships` | `entities:link` |
| `PUT /entities/{id}/primary-asset` | `entities:update` |
| `GET /entities/{id}/versions`, `GET /entities/{id}/versions/diff` | `entities:read` |

## Errors

| Code | HTTP | Meaning |
|---|---|---|
| `VERSION_CONFLICT` | 409 | `expectedVersion` is stale. |
| `CONFLICT_RETRY` | 503 | Too many concurrent writes. The write is retryable. |
| `ENTITY_TOO_LARGE` | 413 | A metadata size or namespace limit would be exceeded. |
| `TRANSACTION_TOO_LARGE` | 413 | The transaction exceeds 100 items or 4 MB. |
| `EXPECTED_VERSION_REQUIRED` | 400 | A versioned batch operation lacks `expectedVersion`. |
| `IDEMPOTENCY_MISMATCH` | 409 | A repeated key carried different input. |
| `DEPENDENCY_FAILED` | 409 | A batch operation depends on a rejected or unattempted one. |
| `NOT_ATTEMPTED` | 409 | A batch operation did not start before the budget ended. |
| `SCHEMA-023`, `SCHEMA-024` | 422 | A link violates the relationship type's endpoint or cardinality contract. |
| `ENT_KIND_CONSTRAINT_VIOLATION` | 422 | A kind change would invalidate existing links. |

## Limits

| Limit | Value |
|---|---|
| Entity name | 1 to 500 characters |
| Entity type id | 1 to 100 characters |
| `mintKey` | At most 512 characters |
| Batch operations | 100 per request |
| Batch body | 1 MB |
| Batch start budget | 20 seconds |
| Idempotency key | 1 to 200 characters |
| Idempotency record | 24 hours |
| Transaction | 100 items, 4 MB |

## Related

- [Overview](overview.md)
- [Data model](data-model.md)
- [Activity](activity.md)
- [Metadata](metadata.md)
- [Provenance](../../concepts/provenance.md)
- [Nodes](../nodes/overview.md)
