---
type: Domain Topic
title: Entities person identity, faces and evidence
description: How the service stores face vectors and evidence bindings, identifies a probe, mints identities from unattended runs, resolves observed people, and keeps appearance rollups.
status: draft
owners:
- media-platform
sources:
- id: faces-route
  title: backend/src/entities/api/routes/faces.py
  resource: ../../../backend/src/entities/api/routes/faces.py
- id: face-mint-route
  title: backend/src/entities/api/routes/face_mint.py
  resource: ../../../backend/src/entities/api/routes/face_mint.py
- id: identify-route
  title: backend/src/entities/api/routes/identify.py
  resource: ../../../backend/src/entities/api/routes/identify.py
- id: evidence-route
  title: backend/src/entities/api/routes/evidence.py
  resource: ../../../backend/src/entities/api/routes/evidence.py
- id: by-evidence-route
  title: backend/src/entities/api/routes/by_evidence.py
  resource: ../../../backend/src/entities/api/routes/by_evidence.py
- id: evidence-domain
  title: backend/src/entities/domain/evidence.py
  resource: ../../../backend/src/entities/domain/evidence.py
- id: face-collection-route
  title: backend/src/entities/api/routes/face_collection.py
  resource: ../../../backend/src/entities/api/routes/face_collection.py
- id: platform-face-indexes
  title: backend/src/entities/api/routes/platform_face_indexes.py
  resource: ../../../backend/src/entities/api/routes/platform_face_indexes.py
- id: face-index-provisioner
  title: backend/src/entities/infra/face_index_provisioner.py
  resource: ../../../backend/src/entities/infra/face_index_provisioner.py
- id: provision-face-index-worker
  title: backend/src/entities/workers/provision_face_index/handler.py
  resource: ../../../backend/src/entities/workers/provision_face_index/handler.py
- id: index-erasure
  title: backend/src/entities/workers/erasure/index_erasure.py
  resource: ../../../backend/src/entities/workers/erasure/index_erasure.py
- id: identity-repository
  title: backend/src/entities/infra/identity_repository.py
  resource: ../../../backend/src/entities/infra/identity_repository.py
- id: rekognition-adapter
  title: backend/src/entities/infra/rekognition.py
  resource: ../../../backend/src/entities/infra/rekognition.py
- id: face-collection-domain
  title: backend/src/entities/domain/face_collection.py
  resource: ../../../backend/src/entities/domain/face_collection.py
- id: person-resolve-route
  title: backend/src/entities/api/routes/person_resolve.py
  resource: ../../../backend/src/entities/api/routes/person_resolve.py
- id: person-split-route
  title: backend/src/entities/api/routes/person_split.py
  resource: ../../../backend/src/entities/api/routes/person_split.py
- id: person-resolution-domain
  title: backend/src/entities/domain/person_resolution.py
  resource: ../../../backend/src/entities/domain/person_resolution.py
- id: match-exclusions-route
  title: backend/src/entities/api/routes/match_exclusions.py
  resource: ../../../backend/src/entities/api/routes/match_exclusions.py
- id: rollups-route
  title: backend/src/entities/api/routes/rollups.py
  resource: ../../../backend/src/entities/api/routes/rollups.py
- id: rollup-worker
  title: backend/src/entities/workers/rollup/handler.py
  resource: ../../../backend/src/entities/workers/rollup/handler.py
- id: identity-features
  title: layers/shared-utilities/python/shared_utilities/identity_features.py
  resource: ../../../layers/shared-utilities/python/shared_utilities/identity_features.py
- id: base-config
  title: infra/base-config.json
  resource: ../../../infra/base-config.json
---

# Entities person identity, faces and evidence

## Overview

The service holds the identity records that pipelines and reviewers build for people: a stored
face vector in a tenant Rekognition collection, evidence bindings of other kinds, keep-distinct
decisions, resolved observations and appearance rollups. Biometric storage is gated by deployment
flags. The service is the only code that indexes a face vector, and every stored binding records who
or what authorized it.

## Rules and behaviour

### Deployment flags

The `faces` block of the deploy configuration (`infra/base-config.json`) sets what the routes allow.
Each flag reaches the Lambdas as an environment variable, and an absent variable reads as false. Only
the literal `true` counts.

| Flag | Default | Effect |
|---|---|---|
| `faces.enabled` | `true` | Identification and face search exist. |
| `faces.enrollment_enabled` | `true` | `POST /entities/{id}/faces` and face indexing exist. With it off the route answers 404. |
| `faces.suggestion_enabled` | `true` | Read by the face pipeline nodes. See [Nodes](../nodes/overview.md). |
| `faces.auto_accept_matches` | `true` | Read by the face pipeline nodes. See [Nodes](../nodes/overview.md). |
| `faces.unattended_identities` | `true` | Whether a `policyRef` can authorize an identity transition. |
| `faces.celebrity_naming_enabled` | `true` | Read by the face pipeline nodes. See [Nodes](../nodes/overview.md). |
| `faces.run_artifact_ttl_days` | `30` | Lifetime of run artifacts, deleted by the retention sweeper. |

### Face indexes

A tenant's face vectors live in Rekognition collections, called face indexes.

- The collection id is derived from the tenant at call time: `{prefix}-{env}-t-{tenantSlug}-{hash8}`,
  where the hash is the first 8 hexadecimal characters of SHA-256 over the raw tenant id. The `t-`
  infix keeps tenant collections disjoint from transient per-run collections
  (`{prefix}-{env}-transient-*`). Code resolves ids through the registry row `FACECOLLECTION#`, never by
  deriving them again.
- Each tenant has a default index, created eagerly on `TenantCreated` and `TenantReactivated` by
  `provision_face_index`, from the tenant lifecycle projection, by the deploy-time seed, and by a
  scheduled sweep. Provisioning is idempotent: a conditional put on the registry row claims the work,
  only the winner calls `CreateCollection`, and a lapsed claim is taken over. The worker does nothing
  when `faces.enabled` or `faces.enrollment_enabled` is off, and never provisions for a suspended or
  deleted tenant.
- A tenant can have custom indexes, at most 10 (`MAX_CUSTOM_FACE_INDEXES`). Each entity type routes to
  at most one index through its `FACEINDEXROUTE#` row. An identity's vectors live in exactly one
  index.
- `GET /entities/face-collection` resolves the caller's collection for pipeline nodes. It answers
  `exists: false` when the registry has no row yet.

Platform administrators manage any tenant's indexes through the routes below.
The tenant comes from the path. The edge maps each route to `platform.faces:read` or
`platform.faces:manage`, which a tenant-wide `*:*` grant never satisfies, and each handler checks the
capability again.

| Route | Permission | Effect |
|---|---|---|
| `GET` `/entities/platform/tenants/{tenantId}/face-indexes` | `platform.faces:read` | Lists the indexes with member counts. |
| `POST` `/entities/platform/tenants/{tenantId}/face-indexes` | `platform.faces:manage` | Creates an index (`indexSlug` 1 to 64 characters, `displayName` 1 to 120, up to 50 `associatedEntityTypes`, `searchable`). Disabled when enrollment is off. |
| `PATCH` `/entities/platform/tenants/{tenantId}/face-indexes/{slug}` | `platform.faces:manage` | Changes the name, the routed entity types or `searchable`. |
| `POST` `/entities/platform/tenants/{tenantId}/face-indexes/{slug}/erasure` | `platform.faces:manage` | Marks the index `erasing`, removes its type routes and publishes `FaceIndexErasureRequested`. |
| `GET` `/entities/platform/tenants/{tenantId}/face-indexes/{slug}/erasure` | `platform.faces:read` | Reads the paged erasure job. |

The erasure worker is the only principal that can delete a collection or its vectors.

### Attaching a face

`POST /entities/{id}/faces` (`entities.faces:attach`) stores one face vector. It is the only
`IndexFaces` call site in the deployment. The body names a crop in the derived bucket (`cropKey`), the
source asset and representation, the frame time and bounding box, an `authorization` block, and an
optional `faceIndex` that is honoured only while the identity has no recorded home.

1. The route runs `DetectFaces` on the crop first. A crop with no face, or with more than one, is
   refused with 422 `FACE_CROP_UNUSABLE`. `IndexFaces` stores the vector before its response can
   show a second face, and the API role cannot delete vectors, so a check after indexing would leave
   a vector behind.
2. It calls `IndexFaces`, then writes the face row, the pointer row, the member row and the
   profile in one transaction keyed on the face id that Rekognition returns. A retry converges. A
   transaction cancelled only by `TransactionConflict` is re-sent with jittered backoff.
3. The collection update is conditioned on an active entity and an active index, so an attach cannot
   commit into an erasing index. A repeated attach is idempotent.

If the transaction fails after `IndexFaces` succeeded, the vector has no row. The route records the
orphan under `ORPHANFACE#` and the retention sweeper reconciles it (see [lifecycle](lifecycle.md)).
`GET /entities/{id}/faces` (`entities.faces:read`) lists the stored faces.
`DELETE /entities/{id}/faces/{faceId}` (`entities.faces:remove`) deactivates a face: the row stays with
Activity, the pointer goes at once, so `identify` stops returning it, and the sweeper deletes the
vector on its next run. Both removal routes need an active entity. The service sets no cap on the number of faces
per identity.

### Unattended resolve and mint

`POST /entities/faces/resolve` (`entities.faces:attach`, and `entities:create` to mint) serves the
unattended pipeline path. Only service principals may call it. It needs `policyRef` and `runId`
authorization and a `mintKey`.

1. `DetectFaces` checks the crop (422 `FACE_CROP_UNUSABLE`, nothing written).
2. The route takes the tenant's face-mint lease (`FACEMINTLEASE#mint`): a conditional put succeeds
   when no row exists or the stored expiry has passed. The lease lasts 20 seconds. A caller that
   cannot get it within 15 seconds receives 503 `FACE_MINT_BUSY`, and nothing was written. The owner
   releases the lease in a `finally` block, conditioned on its own owner id.
3. It searches every active, searchable index for the crop, at `acceptSimilarity`. That value defaults
   to 99 and cannot be set below 95.
4. A match with a live identity and no match exclusion answers `reused`, and writes nothing.
5. Otherwise it mints the entity (with `mintKey`, so a retry converges and without following merges)
   and enrolls the crop.

The lease is per tenant, not per index, because the search covers every index.

### Identify

`POST /entities/identify` (`entities.faces:identify`) ranks the identities a probe may be.

- `modality` is required. `face` runs `SearchFacesByImage` against every active, searchable index of
  the tenant, in parallel for several indexes, and resolves hits to entities through the
  `ExternalImageId` of each stored face. It is gated by `faces.enabled`, and answers 404 when that is
  off. `voice` is refused with `IDENTIFY_VOICE_GATED`. A celebrity id is an exact key and belongs to
  `GET /entities/by-evidence`.
- `probeKey` names an object in the derived bucket. `maxCandidates` is 1 to 20 (default 5).
  `minSimilarity` is 0 to 100 (default 80).
- Candidates merge by entity, keeping the best similarity, and merge chains resolve once each.
- `singleFaceProbe: true` runs the same crop check as enrollment, so an ambiguous probe is refused
  with 422 `FACE_CROP_UNUSABLE` instead of searching its largest face. The default is `false`.
- The route identifies and never names. No write happens, and an empty registry answers that nobody is
  enrolled, without provisioning a collection.

### Evidence bindings

An evidence binding links a piece of identifying evidence to an entity.

- `POST /entities/{id}/evidence` (`entities.evidence:attach`) takes `modality`, a `pointer` object whose
  shape the domain module validates per modality, an optional `sourceAssetId`, and an `authorization`
  block. The generic modalities are `voice`, `celebrity` and `knowledge_base`. `face` is refused and
  points to the faces route. `voice` is refused with `EVIDENCE_VOICE_GATED` unless voice enrollment is
  on, and it is off by default.
- An evidence binding on a merged entity is refused with 422, which names the surviving entity.
- Every binding records authorization: a `reviewId` (a human decision) or a `policyRef` with a run id
  (an unattended one). A request with neither, or a `policyRef` without a `runId`, is refused as a validation error before any write.
- One transaction writes the forward row `EVIDENCE#{modality}#{key}` in the entity partition, with
  `attribute_not_exists(SK)`, and the reverse pointer `EVPTR#{modality}#{key}` in the control table, with
  `attribute_not_exists(SK) OR entity_id = :eid`. The pointer condition makes one pointer bind one
  identity per tenant.
- A pointer held by a different entity raises a conflict that names the holder. The same entity
  converges on the existing row. When the transaction is cancelled, the code re-reads the holder and
  classifies again.
- `DELETE /entities/{id}/evidence/{modality}/{key}` (`entities.evidence:remove`) sets the forward row to
  `deactivated`, under the condition that it is active, and deletes the pointer, under the condition that
  it is still the entity's. The forward row is never deleted. The entity must be active.
- `GET /entities/{id}/evidence` (`entities.evidence:read`) returns every modality plus a face summary.
  `GET /entities/by-evidence` (`entities:read`) looks up the holder of an exact pointer.

### Keep-distinct decisions

`/entities/match-exclusions` records that two identities must stay separate for automated matching.
`POST` needs `entities.match-exclusions:create`, `GET` needs `entities.match-exclusions:read`, and
`DELETE /entities/match-exclusions/{a}/{b}` needs `entities.match-exclusions:remove`. A decision is
stored in both entities' partitions, so a read by entity id is one query. An expired decision is
filtered out when read. A merge removes any decision between the two entities.

### Person resolution

`POST /entities/resolve` (`entities:create`) decides who each observed person is, from a name, an
affiliation, web sources or a voice handle. It writes the decision under a lease on every name block
that the request touches, so two programmes that resolve the same new person at once get one entity.
The rules run in order:

1. An observation that was resolved before returns its person.
2. An exclusive evidence pointer with a holder returns the holder.
3. Candidates are the live people of the type under any name form, found through the name index and,
   for people from before the index, through search.
4. The remaining rules check web identity, an earlier affiliation and the same asset, and otherwise
   create a person. The outcome is a review when a same-name candidate disagrees on affiliation.

`GET /entities/{id}/observations` lists what a person was resolved from.
`POST /entities/{id}/observations/move` (`entities:transition`, users only) moves observations from
one person to another or to a new person, rebuilds both profiles and name rows, moves the asset's links
and the interview participant links of the moved speaker, and adds a keep-distinct decision. It undoes a
wrong merge. `GET /entities/{id}/affiliations` lists the profile's affiliations, most recently seen
first. Name normalization is shared with the node layer, and a test keeps the two copies equal.

### Appearance rollups

The `rollup` worker projects the identity segment lane into per-entity aggregates. It never trusts
the event payload: it re-reads the lane through the Assets API, writes the run's contribution to
the ledger (`LEDGER#`), then re-folds the affected aggregates (`ROLLUP#`, `AROLLUP#`) from the ledger.
Re-running a run replaces its contribution and does not double it. Appearances with no `personId`
are not aggregated. Anything that cannot be read raises, the SQS record fails and the aggregate keeps
its previous value.

`GET /entities/{id}/rollups` returns one row per asset the identity appears in plus the tenant total.
`GET /entities/assets/{assetId}/rollups` returns who is in an asset, ranked by screen time, with names
resolved. Both need `entities:read`.

## Interfaces

| Route | Permission |
|---|---|
| `POST /entities/{id}/faces`, `POST /entities/faces/resolve` | `entities.faces:attach` |
| `GET /entities/{id}/faces` | `entities.faces:read` |
| `DELETE /entities/{id}/faces/{faceId}` | `entities.faces:remove` |
| `POST /entities/identify` | `entities.faces:identify` |
| `GET /entities/face-collection`, `GET /entities/by-evidence` | `entities:read` |
| Evidence routes | `entities.evidence:attach`, `:read`, `:remove` |
| Match exclusion routes | `entities.match-exclusions:create`, `:read`, `:remove` |
| `POST /entities/resolve` | `entities:create` |
| `GET /entities/{id}/observations`, `GET /entities/{id}/affiliations` | `entities:read` |
| `POST /entities/{id}/observations/move` | `entities:transition` |
| Platform face index routes | `platform.faces:read`, `platform.faces:manage` |
| Rollup routes | `entities:read` |

## Errors

| Code | HTTP | Meaning |
|---|---|---|
| `FACE_CROP_UNUSABLE` | 422 | The crop has no face or more than one. |
| `FACE_MINT_BUSY` | 503 | The mint lease was not free within 15 seconds. |
| `IDENTIFY_VOICE_GATED` | 400 | Voice identification is not available. |
| `EVIDENCE_VOICE_GATED` | 400 | Voice enrollment is off. |
| `FACE_INDEX_MISMATCH` | 422 | A merge across two face indexes. |

## Limits

| Limit | Value |
|---|---|
| Custom face indexes per tenant | 10 |
| Mint lease | 20 seconds; wait budget 15 seconds |
| `acceptSimilarity` on resolve | Default 99; floor 95 |
| Identify candidates | 1 to 20, default 5 |
| Identify minimum similarity | 0 to 100, default 80 |
| Orphan vector grace period | 24 hours |
| Orphan deletions per sweep | 1000 |

## Related

- [Overview](overview.md)
- [Lifecycle](lifecycle.md)
- [Data model](data-model.md)
- [Writes](writes.md)
- [Tenants](../tenants/overview.md)
