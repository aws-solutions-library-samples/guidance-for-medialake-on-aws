---
type: Domain Topic
title: Schema block majors and publishing
description: How a block major is drafted, published, deprecated and archived, and the checks
  and events that each step runs.
status: draft
owners:
- media-platform
sources:
- id: block-versions-routes
  title: backend/src/schema/api/routes/block_versions.py
  resource: ../../../backend/src/schema/api/routes/block_versions.py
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
- id: dependents
  title: backend/src/schema/domain/dependents.py
  resource: ../../../backend/src/schema/domain/dependents.py
- id: origin-fence
  title: backend/src/schema/domain/origin_fence.py
  resource: ../../../backend/src/schema/domain/origin_fence.py
---

# Schema block majors and publishing

## Overview

A major is the unit that a mount pins and that consumers resolve. A block has many majors, and
each follows the lifecycle `draft`, `active`, `deprecated`, `archived`. The table of legal
transitions is the contract `backend/src/schema/domain/lifecycle.json`, which `contracts/schema/lifecycle.json`
links to. Every transition goes through
`backend/src/schema/domain/lifecycle.py`, so the routes do not re-encode it.

## Rules and behaviour

### Creating a draft

`POST /schemas/blocks/{blockId}/versions` needs `schemas:create` and creates a draft.

- The major is `latestMajor` plus 1. The caller never supplies it. Majors start at 1.
- The block must be `active`, or the request is `409` `SCHEMA-064`.
- The body has `fields` (at least one reference), and optionally `granularityPolicy`,
  `relationship` and `keyPolicy`. A reference has `fieldId`, `name`, `required` and `tightenings`,
  and no major, because a field has no version. A draft that lists no field is `422`.
- A draft at the derived number that was never published is replaced. The write conditions on the
  stored status still being `draft`, so a publish that lands meanwhile is not overwritten. A
  major at that number in any other status is `422`. A new number is a conditional create, and a
  race is `409` `SCHEMA-063`.
- A tenant that drafts a major on a system block receives `403` `SCHEMA-007`.
- A segment-plane block needs a granularity policy (`SCHEMA-046`). An asset-plane block must have
  none (`SCHEMA-047`). A relationship-scope block needs a relationship contract, and any other
  scope must have none. Both are `422`.
- Two references that share a name but name different fields are `422` `SCHEMA-045`.
- A key policy is allowed on `entity` and `collection` blocks. Each key must name a field of the
  major or the intrinsic `id`.
- A draft holds an empty field snapshot. No route edits or deletes a draft.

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

### Publishing

`POST /schemas/blocks/{blockId}/versions/{major}/publish` needs `schemas:publish`. The route
checks, in this order:

1. The major is a draft, or `422` `SCHEMA-048`.
2. Every referenced field exists in the tenant or the system catalog, or the request is `422`.
3. A system block references no tenant-origin field (`SCHEMA-062`).
4. Each member tightening narrows its field: only keys that can narrow, an enum only on an enum
   field, a subset of a closed vocabulary, and bounds inside the field's own.
5. The granularity and relationship pairings of the draft still hold, and a relationship contract
   is complete.
6. The presentation pointers resolve against the major's field names.
7. No path changes type (`SCHEMA-065`).
8. The search mapping can be generated, or the request is `422` `SCHEMA-068`.
9. The major stays within the field budget (`SCHEMA-067`).

Then one transaction writes the active version and the `BlockVersionPublished` outbox row. The
version row holds the resolved `fieldSnapshot`, the `contentHash` and `publishedAt`. A separate
conditional update advances `latestMajor`. The route publishes the outbox row and answers `200`
with `{ "version": {...}, "breakingChanges": [] }`. The list is always empty.

The immutability point is the move from draft to active. After it, no route edits the major.

`contentHash` is a hash of the block identifier, the major, the field references and the field
snapshot.

### A published path keeps its type

Publishing compares the type of each path, including the item type of an array, with every
non-draft major of the block, archived ones too. A change is `422` `SCHEMA-065`. A tenant's search
mapping only grows, so a re-typed path could never be mapped. A new type needs a new field name.

### Field budget

Each tenant has one content index per family, `assets` and `entities`, with a limit of 3000
mapped fields. The family keeps a reserve for its baseline and for the system catalog.

| Family | Baseline reserve | System reserve | Tenant budget |
|---|---|---|---|
| `assets` (asset and segment blocks) | 300 | 400 | 11300 |
| `entities` (entity blocks) | 300 | 200 | 11500 |

The check counts the fields of the major's merged mapping together with every other block of the
same origin in the family, over every non-draft major. A system block counts against the system
reserve. A block of scope `representation`, `collection` or `relationship` has no content
document, and the check skips it. A publish over the budget is `422` `SCHEMA-067`.

### Deprecating

`POST .../versions/{major}/deprecate` needs `schemas:deprecate`. The major must be active, or the
request is `422` `SCHEMA-059`. A deprecated major keeps resolving for the mounts that pin it,
accepts writes for existing assignments only. The lifecycle contract marks a deprecated major as not
pinnable, but the mount routes do not enforce it; see [profiles](profiles.md). The response is
`200` with the major, and the write records `BlockVersionDeprecated`.

### Archiving

`POST .../versions/{major}/archive` needs `schemas:archive`. The route first scans the profiles
visible to the caller, which are the tenant's and the system catalog's, for mounts that pin the
major. Any mount, path or slot, refuses the request with `409` `SCHEMA-049`, and the message names
each profile. A major that is not deprecated is `422` `SCHEMA-050`. An archived major does not
resolve and is kept. The write records `BlockVersionArchived`.

`GET /schemas/blocks/{blockId}/dependents` runs the same scan. It lists each pinning mount with its
profile, major and path, and takes an optional `major` filter. On a system block it also lists the
names of the system fields of the highest major that has a field snapshot. A `major` filter that is
not digits is ignored.

### Reading majors

| Route | Behaviour |
|---|---|
| `GET /schemas/blocks/{blockId}/versions` | The majors of a block, ascending, as a page. |
| `GET /schemas/blocks/{blockId}/versions/{major}` | One major with its field snapshot. |
| `GET /schemas/blocks/{blockId}/versions/{major}/artifact` | The compiled artifact of one major. A draft is `422`. |

A major in a path is a plain positive integer. `01` and `1.0` are `422`. The artifact response has
`blockId`, `namespace`, `major`, `compiledSchema`, `contentHash`, `resolvedVersion` (the major as a
string), `schemaStatus` and `fields`. Validators in the Assets and Entities services call it. See
[compilation](compilation.md).

## States and transitions

```mermaid
stateDiagram-v2
    [*] --> draft : create
    draft --> active : publish
    active --> deprecated : deprecate
    deprecated --> archived : archive
    archived --> [*]
```

The diagram shows the major lifecycle. A draft is editable and unresolvable, and accepts
no instance writes. An active major is immutable and resolvable, and accepts writes. A
deprecated major is resolvable. An archived major is terminal.

The lifecycle contract, `backend/src/schema/domain/lifecycle.json`, also marks a draft and a
deprecated major as not pinnable, says a published major freezes its fields, and says an illegal
transition is `409`. The code enforces none of these. The mount routes do not read the status of the
pinned major, the fields stay mutable, and an illegal transition is `422` `SCHEMA-059`.

## Interfaces

| Route | Permission | Success |
|---|---|---|
| `GET /schemas/blocks/{blockId}/versions`, `GET .../{major}`, `GET .../{major}/artifact` | `schemas:read` | `200` |
| `POST /schemas/blocks/{blockId}/versions` | `schemas:create` | `201` |
| `POST .../{major}/publish` | `schemas:publish` | `200` |
| `POST .../{major}/deprecate` | `schemas:deprecate` | `200` |
| `POST .../{major}/archive` | `schemas:archive` | `200` |
| `GET /schemas/blocks/{blockId}/dependents` | `schemas:read` | `200` |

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
| `SCHEMA-048` | 422 | Publishing a major that is not a draft. |
| `SCHEMA-049` | 409 | A mount still pins the major being archived. |
| `SCHEMA-050` | 422 | Archiving a major that is not deprecated. |
| `SCHEMA-059` | 422 | The transition is not legal from the current status. |
| `SCHEMA-062` | 422 | A system block references a tenant-origin field. |
| `SCHEMA-063` | 409 | Another write created or changed the major first. |
| `SCHEMA-064` | 409 | The block is deprecated or archived. |
| `SCHEMA-065` | 422 | A path changes type. |
| `SCHEMA-067` | 422 | The publish exceeds the field budget. |
| `SCHEMA-068` | 422 | No mapping can be generated. |

## Limits

| Limit | Value |
|---|---|
| Fields per index family | 12000, with the reserves in the field budget table |
| Draft fields | At least one |
| `pageSize` | Default 50, at most 200 |

If `latestMajor` fails to advance after the publish transaction, the next draft derives the
number of the active major and is refused with `422`. No route corrects the counter.

## Related

- [Overview](overview.md)
- [Blocks](blocks.md)
- [Compilation](compilation.md)
- [Profiles and composition](profiles.md)
- [Events](events.md)
