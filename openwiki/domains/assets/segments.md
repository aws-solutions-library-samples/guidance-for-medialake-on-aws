---
type: Domain Topic
title: Assets segments, marker bars and comments
description: How timed and spatial segments are stored in versioned lanes, how a lane reaches
  production, review holds, crop plans, marker bars and comment threads.
status: draft
owners:
- media-platform
sources:
- id: assets-manage-segments
  title: backend/src/assets/api/routes/manage_segments.py
  resource: ../../../backend/src/assets/api/routes/manage_segments.py
- id: assets-segment-service
  title: backend/src/assets/domain/segment_service.py
  resource: ../../../backend/src/assets/domain/segment_service.py
- id: assets-review-hold
  title: backend/src/assets/domain/review_hold.py
  resource: ../../../backend/src/assets/domain/review_hold.py
- id: assets-review-promote
  title: backend/src/assets/domain/review_promote.py
  resource: ../../../backend/src/assets/domain/review_promote.py
- id: assets-crop-lane-rules
  title: backend/src/assets/domain/crop_lane_rules.py
  resource: ../../../backend/src/assets/domain/crop_lane_rules.py
- id: assets-marker-bars
  title: backend/src/assets/domain/marker_bars.py
  resource: ../../../backend/src/assets/domain/marker_bars.py
- id: assets-namespace-config-resolver
  title: backend/src/assets/infra/namespace_config_resolver.py
  resource: ../../../backend/src/assets/infra/namespace_config_resolver.py
- id: assets-comments
  title: backend/src/assets/api/routes/comments.py
  resource: ../../../backend/src/assets/api/routes/comments.py
- id: assets-index-segments
  title: backend/src/assets/workers/index_segments
  resource: ../../../backend/src/assets/workers/index_segments
- id: assets-review-decision
  title: backend/src/assets/workers/review_decision
  resource: ../../../backend/src/assets/workers/review_decision
- id: error-codes
  title: layers/shared-utilities/python/shared_utilities/exceptions.py
  resource: ../../../layers/shared-utilities/python/shared_utilities/exceptions.py
---

# Assets segments, marker bars and comments

## Overview

A **segment** is a piece of metadata anchored to part of an asset: a time range, a time point, a
region of an image or frame, or a page range. Segments of one kind are kept in a **lane**, which
is one metadata namespace, for example a lane of shots or a lane of transcript sentences. A lane
is versioned like any other namespace: every write creates an immutable version, and an alias
names the `production`, `candidate` and `latest` versions. Segment boundaries use OpenTimelineIO
rational time, so a boundary on a frame stays on that frame.

**Marker bars** are the read projection of every lane on an asset, used by every surface that
shows segments. **Comments** form threads on an asset or on one of its segments.

## Rules and behaviour

### Writing a lane

| Route | Use |
|---|---|
| `POST /assets/{assetId}/segments` | Write 1 to 1,000 segments of one lane, validated and published atomically. Used by pipelines and imports. |
| `POST /assets/{assetId}/segments/commit` | Publish a candidate version assembled earlier, by moving the alias. |
| `POST /assets/{assetId}/segments/edit` | Change fields of one segment interactively. Copies the complete lane, applies one change, revalidates every segment and commits a new version. |

- Each write is validated against the lane's segment schema. Every segment's range must start
  within the asset's duration; its end may exceed the duration by a small tolerance.
- A version's outcome follows the lane's write mode (`direct`, `gated` or `review`), as for
  [metadata](metadata.md). An edit of a candidate base stays a candidate.
- Pipeline authority and namespace grants apply as for metadata.
- An edit names the version it was based on and the candidate it observed. If the lane moved
  since, or a candidate appeared, the edit is refused before anything is allocated.
- An edit may change only the fields the lane's compiled schema marks editable.
- A lane whose schema block has only deprecated majors is validated against the deprecated major,
  and the write carries a warning. A lane whose block is archived refuses writes.
- Each version row (`V#`, `VA#`) stores `block_version`, the full `MAJOR.MINOR.PATCH` of the
  artifact the rows were checked against, beside the author and provenance. A held write keeps
  its stamp through promote. The versions read returns it, and a row written without a stamp has
  none.

### Reading a lane

| Route | Returns |
|---|---|
| `GET /assets/{assetId}/segments` | The state of every lane, and the segments of one lane. |
| `GET /assets/{assetId}/segments/versions` | One lane's versions, newest first. |
| `GET /assets/{assetId}/segments/diff` | Segments added, removed and changed between two versions. |
| `GET /assets/{assetId}/segments/compare` | Two versions aligned in time, for comparing two producers. |
| `GET /assets/{assetId}/marker-bars` | Every lane as one list, with each lane's field descriptors, write mode and edit endpoint. |

The marker-bar projection reads each lane's field descriptors and write mode from the same
configuration the edit command uses. When the grants, policy, schema binding or compiled schema
cannot be resolved, the lane is shown without an edit endpoint.

### Crowded chunks

A lane stores each chunk as one item. When the rows of a chunk pass the 350 KiB item limit (an open
block such as `appearances.people` carries extra keys per row), the rows continue in `C#{chunk}#P{n}`
items, written in the same transaction as the base item and joined on read. Its history image
continues the same way, and so do staged rows (`P#{version}#{chunk}#P{n}`): a held write, an open
assembly and a write too large for one transaction stage each chunk as a base item and parts in one
transaction, under the same item cap, and the staging is refused before a version number is taken
when it would not fit. No row is dropped, and a block has no chunking setting to change. The base item
names its part count: a read joins exactly those parts, ignores a part whose base is gone, and refuses
a chunk missing a part unless the chunk is past its retention (then it reads as gone). A rewrite deletes
parts beyond what the new rows fill, and an erasure that changes a part also writes the base so search
projects the chunk again. A chunk takes at most four items (about 1.4 MB of rows), so a replace of the
chunk and its history fits one transaction; a write past that is refused before anything is stored and
tells the caller to write fewer or smaller segments in that time span. A single
segment larger than one item is refused too: `422 SEGMENT_CHUNK_TOO_LARGE` names the segment and its size,
and the caller makes the segment smaller (a shorter text or fewer extra payload fields). The same code
answers a promote that changes more chunks than one transaction holds; that caller writes a narrower
range per call.

### Writes that fail part-way

A lane's row count (`productionCount`) moves in the same transaction as each chunk it counts: an
append writes each chunk with its count, and a write too large for one transaction counts each batch
as it applies, and takes the count back with each chunk a rollback restores. A write that stores
some chunks and then fails has counted exactly the rows it stored. An append records its range and
moves the lane's head only after every chunk is stored, so a failed append claims no coverage. A
held write stages its rows first and creates its pending version, pointer and pending count in one
transaction last, so a failed stage leaves nothing to review. Readers can still see the chunks a
failed write stored, next to the older rows of the chunks it did not reach; the next write of the
range replaces them.

### Promote, rollback and redaction

- `POST /assets/{assetId}/segments/promote` applies one or several pending versions of a lane.
  Each is a per-chunk compare-and-swap on the rows it was built on; a version whose rows changed
  underneath answers 409 naming the ranges, and the others still apply. There is no rollback route.
- `POST /assets/{assetId}/segments/redact` clears a named field in every version of one lane.
  It is allowed on archived and trashed assets, because erasure does not wait for a restore.

### Review holds

`POST /assets/{assetId}/segments/review-hold` holds a lane for a review: while the hold stands,
`production` moves only when that review approves.

- The review must exist in the tenant, be about this asset and still be deciding. The version
  under review is read from the review's subject, not from the request.
- While the hold stands, promote and rollback are refused, and a write with
  `destination: auto` lands as a candidate with `gateReason: held_for_review`.
- When the review is approved, the `review_decision` worker re-reads it and promotes each lane
  still held for it.
- A hold whose review was cancelled, timed out or deleted does not apply. The next
  write clears it, and `GET /assets/{assetId}/segments` reports `reviewHold: null` for it.
- A standing hold reports the review's status, so a client can show whether it is in review,
  approved or rejected.

### Crop plans

A reframing crop plan is a lane named `reframe.crop.<ratio>`, or `reframe.crop.<ratio>.<slug>`
for a named plan, for example `reframe.crop.9x16.tiktok-hero`. The Schema service creates a
named lane on first save. Every crop lane is checked against the shape its ratio requires.

### Search indexing

The `index_segments` worker reads the `assets` table's stream and projects approved segment
versions into the tenant's `segments_{t}` index (`document_kind: segment`), parking a write
that finds the index missing as `index_assets` does. A second handler refreshes the entity fields on an
asset's segment documents when an entity link, merge or deletion is published.

### Comments

A thread belongs to an asset or to one subject of it, named by a reference key
(`?subject=<refKey>`). Comments may mention people; `GET /assets/comments/mentionable` lists who
may be mentioned. Writing a comment needs an `active` asset.

`POST /assets/{assetId}/comments` also takes two optional fields for service callers such as a
pipeline node.

- `idempotencyKey` (up to 128 characters) is a retry key. The same key on the same subject by the
  same author returns the first comment and writes no second row. The Add Asset Comment node builds
  it from the execution, the step, the Map iteration, the asset and the representation, so a retried
  step posts once and each iteration posts once.
- `authorLabel` (up to 120 characters) is the name shown for the author. Only a service caller may
  send it; any other caller gets `403`. The node sends "Pipeline: <pipeline name>".

| Route | Purpose |
|---|---|
| `GET /assets/{assetId}/comments` | The asset's thread, or one subject's. |
| `POST /assets/{assetId}/comments` | Add a comment. |
| `PUT /assets/{assetId}/comments/{commentId}` | Edit a comment. |
| `DELETE /assets/{assetId}/comments/{commentId}` | Delete a comment. |

## Interfaces

Events: `AssetMetadataUpdated` and `MetadataAliasUpdated` for lane writes and alias moves.
`ReviewDecisionSubmitted` is consumed from the Reviews service. See [events](events.md).

## Errors

| Code | Condition |
|---|---|
| `SEGMENT_VALIDATION_FAILED` (422) | A segment does not follow the lane's schema, or falls outside the asset's duration. |
| `SEGMENT_FIELD_NOT_EDITABLE` | An edit changes a field the schema does not mark editable. |
| `SEGMENT_STALE_BASE` | The lane moved past the edit's base version. |
| `SEGMENT_CANDIDATE_MOVED` | A candidate appeared or changed after the editor read the lane. |
| `SEGMENT_VERSION_CONFLICT` (409) | Another write moved the lane concurrently. |
| `SEGMENT_ID_CONFLICT` | Two segments in one write share an identifier. |
| `SEGMENT_GRAIN_MISMATCH` (422) | The namespace is not a segment namespace, so it cannot hold segments. |
| `SEGMENT_SCHEMA_UNAVAILABLE` | An edit's bound schema artifact could not be resolved. |
| `METADATA_NAMESPACE_NOT_GOVERNED` (422) | A write, commit or edit names a namespace no schema block claims. Nothing is stored. |
| `METADATA_NAMESPACE_NO_USABLE_MAJOR` (422) | The namespace's block has no active or deprecated major, including an archived block. Nothing is stored. |
| `METADATA_NAMESPACE_WRONG_SCOPE` (422) | A write, edit, commit, promote, reject, revert or restore names a block of scope `representation` (a per-file namespace). Nothing is stored. |
| `SCHEMA_UNAVAILABLE` (503) | A write, commit or edit could not read the namespace's configuration. Nothing is stored; there is no degraded candidate write. Promote and reject answer the same 503 and move nothing. |
| `REVIEW_REQUIRED` (409) | Promote or rollback of a lane held for an open review, or of another version than the approved one. |
| `REVIEW_REJECTED` (409) | Promote of a lane whose held review ended without approval, usually because it was rejected. |

The `SEGMENT_*` codes are defined in the shared error catalog
(`layers/shared-utilities/python/shared_utilities/exceptions.py`). `REVIEW_REQUIRED` and
`REVIEW_REJECTED` are raised by `domain/review_hold.py`.

## Limits

| Limit | Value |
|---|---|
| Segments per write | 1,000 |
| Request body | 5 MiB |
| Segments per page of a lane read | 100 by default, at most 500 |

## Related

- [Metadata](metadata.md)
- [Data model](data-model.md)
- [Reviews](../reviews/overview.md)
