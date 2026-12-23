---
type: Domain Topic
title: Schema block versions and publishing
description: How a block version is drafted, published as a major, minor or patch, superseded,
  deprecated and archived, and the checks and events that each step runs.
status: draft
owners:
- media-platform
sources:
- id: block-versions-routes
  title: backend/src/schema/api/routes/block_versions.py
  resource: ../../../backend/src/schema/api/routes/block_versions.py
- id: bump-classifier
  title: backend/src/schema/domain/bump_classifier.py
  resource: ../../../backend/src/schema/domain/bump_classifier.py
- id: live-version
  title: backend/src/schema/domain/live_version.py
  resource: ../../../backend/src/schema/domain/live_version.py
- id: lifecycle-code
  title: backend/src/schema/domain/lifecycle.py
  resource: ../../../backend/src/schema/domain/lifecycle.py
- id: lifecycle-contract
  title: contracts/schema/lifecycle.json
  resource: ../../../contracts/schema/lifecycle.json
- id: field-budget
  title: backend/src/schema/domain/field_budget.py
  resource: ../../../backend/src/schema/domain/field_budget.py
- id: granularity-policy
  title: backend/src/schema/domain/granularity_policy.py
  resource: ../../../backend/src/schema/domain/granularity_policy.py
- id: origin-fence
  title: backend/src/schema/domain/origin_fence.py
  resource: ../../../backend/src/schema/domain/origin_fence.py
---

# Schema block versions and publishing

## Overview

A block version is `MAJOR.MINOR.PATCH`. Each published version is its own immutable row, and a
block has at most one draft. The major is the unit a binding names. Inside a major only the
newest row is live; an older row of the same major is `superseded`. A row follows the lifecycle
`draft`, `active`, then `superseded` or `deprecated` and `archived`. The table of legal
transitions is the contract `backend/src/schema/domain/lifecycle.json`, which `contracts/schema/lifecycle.json`
links to. Every transition goes through
`backend/src/schema/domain/lifecycle.py`, so the routes do not re-encode it.

## Rules and behaviour

### The draft

| Route | Permission | Does |
|---|---|---|
| `POST /schemas/blocks/{blockId}/draft` | `schemas:create` | Creates the draft. `201`. |
| `GET /schemas/blocks/{blockId}/draft` | `schemas:read` | Reads it with its `ETag`. |
| `PUT /schemas/blocks/{blockId}/draft` | `schemas:update` | Replaces its content. `If-Match` is required (`428` without it, `412` when stale). |
| `DELETE /schemas/blocks/{blockId}/draft` | `schemas:update` | Drops it. `204`. |
| `POST /schemas/blocks/{blockId}/draft/preview` | `schemas:update` | Returns the bump, the new version and the changes. Writes nothing. |
| `POST /schemas/blocks/{blockId}/draft/publish` | `schemas:publish` | Publishes it. `200`. |

- The draft starts as a copy of the live row of `baseMajor` (default: the newest live major), or
  empty for a block with nothing live. A body with `fields` is the draft's whole content and
  replaces the copy. The draft has no number and records `baseVersion`.
- A second draft is `409` `SCHEMA-021`, enforced by the conditional write.
- A minor or patch builds only on an `active` major; a deprecated base is `409` `SCHEMA-074`.
- The block must be `active`, or the request is `409` `SCHEMA-064`.
- The content is `fields` (at least one reference), and optionally `granularityPolicy`,
  `relationship`, `keyPolicy` and `open`. A reference has `fieldId`, `name`, `required`,
  `tightenings` and `sourceTag`, and no major, because a field has no version. An empty
  field list is `422`.
- A `sourceTag` is `<standard>:<path>`: a lowercase standard (at most 32 characters) and a dotted
  path (at most 256 characters) of the form the raw-tag flattener writes (list positions are path
  segments). It is allowed only on a block of scope `representation`, which is where per-file
  values are filled from raw tags. A bad tag, or a tag on any other scope, is `422` `SCHEMA-076`.
  Changing a tag is a patch.
- A tenant that writes a draft on a system block receives `403` `SCHEMA-007`.
- A segment-plane block needs a granularity policy (`SCHEMA-046`). An asset-plane block must have
  none (`SCHEMA-047`). A relationship-scope block needs a relationship contract, and any other
  scope must have none. Both are `422`.
- Two references that share a name but name different fields are `422` `SCHEMA-045`.
- A key policy is allowed on `entity` and `collection` blocks. Each key must name a field of the
  major or the intrinsic `id`.
- A draft holds an empty field snapshot.

### Granularity policy

A segment-plane major declares at what grain its documents exist.

| Key | Meaning |
|---|---|
| `enabled` | Whether coalescing is on. |
| `targetDurationMs` | Window length. It must be above 0 when enabled. Windows tile; the stride equals the target. |
| `minimumDurationMs`, `maximumDurationMs` | The minimum must not exceed the target, and the maximum must not be below it. |
| `boundaryStrategy` | `fixed` or `source_aligned`. |
| `boundarySnapToleranceMs`, `phrasePaddingMs` | Not negative. The padding must stay below the target. |
| `inclusionThreshold` | A ratio from 0 to 1. |
| `textFields`, `correlationFields`, `aggregateFields`, `memberFields` | The role of each queryable field. A field has one role, and every role must name a field of the major or `timerange`. |
| `emitPartialFinalUnit`, `policyVersion` | Whether a short last window is emitted, and the policy revision. |

An aggregate function is one of `min`, `max`, `mean` or `sum`. A violation is `422`. The request
model is closed, so a misspelt key is `400`.

### Relationship contract

A relationship-scope major carries `sourceTypes`, `targetTypes`, `cardinality`
(`one_to_one`, `one_to_many`, `many_to_one` or `many_to_many`), `reverseLabel`, `allowCircular`,
`hierarchy` and `endpointConstraints`. A draft accepts any shape. Publishing requires at least one
source type, one target type and a reverse label, and checks the constraints (`SCHEMA-023`). The
Entities service enforces the contract when it links entities.

### The bump

The server picks the bump by comparing the draft with the live row of its base major
(`bump_classifier.py`). The largest bump found wins.

| Change | Bump |
|---|---|
| Remove or rename a field; add a required field; optional to required | Major |
| Close an open block; add a tightening, remove an enum value, narrow a bound | Major |
| Remove an endpoint type, narrow cardinality, refuse circular links, add or narrow an endpoint constraint | Major |
| Change the key rule or the granularity policy | Major |
| Add an optional field; required to optional; open a closed block; relax any of the above | Minor |
| Change a field's raw tag path (`sourceTag`) | Patch |

A change no row names is `422` `SCHEMA-071`. A draft equal to its base is `422` `SCHEMA-072`.
A block's first version is `1.0.0`.

### Publishing

`POST /schemas/blocks/{blockId}/draft/publish` checks, in this order:

1. The base major is still `active` (`SCHEMA-074`), and the bump is classified.
2. Every referenced field exists in the tenant or the system catalog, or the request is `422`.
3. A system block references no tenant-origin field (`SCHEMA-062`).
4. Each member tightening narrows its field.
5. The granularity and relationship pairings still hold, and a relationship contract is complete.
6. The presentation pointers resolve against the draft's field names.
7. No path changes type (`SCHEMA-065`).
8. The search mapping can be generated, or the request is `422` `SCHEMA-068`.
9. The version stays within the field budget (`SCHEMA-067`).

A major starts a new line at `latestMajor + 1`; older majors stay live. A minor or patch is the
next number of the base major. One transaction then writes the new row (a conditional create),
marks the previous live row of that major `superseded` (conditional on its `contentHash` and
status), deletes the draft, moves the block's `publishSeq` (conditional on the value read) and,
for a major, `latestMajor`, and records the `BlockVersionPublished` outbox row. A lost condition
is `409` `SCHEMA-063` and writes nothing. The response is `200` with `version`, `bump`,
`baseVersion` and `changes`; `preview` returns the same plan.

`publishSeq` rises on every publish. It is the mapping revision the index reconcile compares
and the eligibility projection's ordering key, so a minor is seen.

`contentHash` covers the block identifier, the full version, the field references and the field
snapshot, so every row has its own.

### A published path keeps its type

Publishing compares the type of each path, including the item type of an array, with every
earlier row of the block: superseded, deprecated and archived ones, and the rows of the same
major too, so a minor cannot re-type a path. A change is `422` `SCHEMA-065`. A tenant's search
mapping only grows, so a re-typed path could never be mapped. A new type needs a new field name.

### Field budget

Each tenant has one content index per family, `assets` and `entities`, with a limit of 3000
mapped fields. The family keeps a reserve for its baseline and for the system catalog.

| Family | Baseline reserve | System reserve | Tenant budget |
|---|---|---|---|
| `assets` (asset and segment blocks) | 300 | 400 | 11300 |
| `entities` (entity blocks) | 300 | 200 | 11500 |

The check counts the fields of the major's merged mapping together with every other block of the
same origin in the family, over every published row. A system block counts against the system
reserve. A block of scope `representation`, `collection` or `relationship` has no content
document, and the check skips it. A publish over the budget is `422` `SCHEMA-067`.

### Deprecating

`POST .../versions/{major}/deprecate` needs `schemas:deprecate` and acts on the major's live row,
which must be `active` (`SCHEMA-059` otherwise). The major is withdrawn from new use; its live row
still resolves. Older rows stay `superseded`. The write records `BlockVersionDeprecated` with the
full `version` and the `major`.

### Archiving

`POST .../versions/{major}/archive` needs `schemas:archive` and acts on the live row of a
deprecated major (`SCHEMA-050` otherwise). There is no guard on what still uses the major: other
services hold bindings this service does not read. Archiving the block's last live major needs
the body `{"confirm": true}`, or the request is `409` `SCHEMA-073`. The write records
`BlockVersionArchived`. A path that names a full version is `422`: these routes act on a major.
`GET /schemas/blocks/{blockId}/impact` lists what depends on the block from schema-owned data: its
live versions, the extension blocks that name its type, the variant lanes and the name history.
Bindings held by other services bind a namespace, so the caller joins them.

### Reading versions

| Route | Behaviour |
|---|---|
| `GET /schemas/blocks/{blockId}/versions` | Every published row, ascending by version, as a page. |
| `GET /schemas/blocks/{blockId}/versions/{version}` | One row with its field snapshot. |
| `GET /schemas/blocks/{blockId}/versions/{version}/artifact` | The compiled artifact of one row. |

`{version}` is a major (`2`), which names that major's live row, or a full version (`2.1.0`),
which names that exact row. Leading zeros and `1.2` are `422`. The artifact response has
`blockId`, `namespace`, `version`, `major`, `compiledSchema`, `contentHash`, `resolvedVersion`
(the full version), `schemaStatus` and `fields`. Validators in the Assets and Entities services
call it. See [compilation](compilation.md).

The newest live major is the highest `active` major, else the highest `deprecated` one
(`live_version.py`, and `shared_utilities.block_versions` for the entities type catalog).

## States and transitions

```mermaid
stateDiagram-v2
    [*] --> draft : create
    draft --> active : publish
    active --> superseded : publish of a newer minor or patch
    active --> deprecated : deprecate
    deprecated --> archived : archive
    superseded --> [*]
    archived --> [*]
```

The diagram shows a row's lifecycle. A draft is editable and unresolvable. An active row is
immutable and resolvable, and accepts writes. A superseded row is history and never resolves. A
deprecated major still resolves. An archived major is terminal.

The lifecycle contract, `backend/src/schema/domain/lifecycle.json`, also says a published major
freezes its fields and says an illegal transition is `409`. The code enforces neither: the fields
stay mutable, and an illegal transition is `422` `SCHEMA-059`.

## Interfaces

| Route | Permission | Success |
|---|---|---|
| `GET /schemas/blocks/{blockId}/versions`, `GET .../{version}`, `GET .../{version}/artifact` | `schemas:read` | `200` |
| `POST /schemas/blocks/{blockId}/draft`, `GET`, `PUT`, `DELETE` the same path | `schemas:create`, `schemas:read`, `schemas:update` | `201`, `200`, `200`, `204` |
| `POST .../draft/preview` | `schemas:update` | `200` |
| `POST .../draft/publish` | `schemas:publish` | `200` |
| `POST .../{major}/deprecate` | `schemas:deprecate` | `200` |
| `POST .../{major}/archive` | `schemas:archive` | `200` |
| `GET /schemas/blocks/{blockId}/impact` | `schemas:read` | `200` |

Each lifecycle write records its event in the outbox with the version row. See
[events](events.md).

## Errors

| Code | Status | Cause |
|---|---|---|
| `SCHEMA-001` | 404 | The block or major does not exist. |
| `SCHEMA-007` | 403 | A tenant changes a major of a system block. |
| `SCHEMA-023` | 422 | A relationship contract has no endpoint types, or a malformed constraint. |
| `SCHEMA-045` | 422 | Two references share a name but name different fields. |
| `SCHEMA-046` | 422 | A segment-plane major has no granularity policy. |
| `SCHEMA-047` | 422 | An asset-plane major has a granularity policy. |
| `SCHEMA-021` | 409 | The block already has a draft. |
| `SCHEMA-050` | 422 | Archiving a major that is not deprecated. |
| `SCHEMA-059` | 422 | The transition is not legal from the current status. |
| `SCHEMA-062` | 422 | A system block references a tenant-origin field. |
| `SCHEMA-063` | 409 | Another publish or write changed the block or the row first. |
| `SCHEMA-064` | 409 | The block is deprecated or archived. |
| `SCHEMA-065` | 422 | A path changes type. |
| `SCHEMA-067` | 422 | The publish exceeds the field budget. |
| `SCHEMA-068` | 422 | No mapping can be generated. |
| `SCHEMA-071` | 422 | The draft changes something the bump table does not name. |
| `SCHEMA-072` | 422 | The draft equals its base. |
| `SCHEMA-073` | 409 | Archiving the last live major without `confirm: true`. |
| `SCHEMA-074` | 409 | The draft's base major is not `active`. |
| `SCHEMA-075` | 409 | A block with a published version, or a field a published version uses, is deleted. |
| `SCHEMA-076` | 422 | A `sourceTag` is malformed, or sits on a block whose scope is not `representation`. |

## Limits

| Limit | Value |
|---|---|
| Fields per index family | 12000, with the reserves in the field budget table |
| Draft fields | At least one |
| `pageSize` | Default 50, at most 200 |

A stale `latestMajor` cannot overwrite a row: the new row is a conditional create, so the
publish is `409` `SCHEMA-063`.

## Related

- [Overview](overview.md)
- [Blocks](blocks.md)
- [Compilation](compilation.md)
- [Events](events.md)
