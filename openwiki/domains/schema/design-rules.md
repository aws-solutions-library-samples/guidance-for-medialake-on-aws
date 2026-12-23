---
type: Domain Topic
title: Schema design rules and retired concepts
description: The schema rules that no other page states, the concepts that earlier schema documents described and the code no longer has, and the decision to leave probed facts unversioned.
status: draft
owners:
- media-platform
sources:
- id: records
  title: backend/src/schema/domain/records.py
  resource: ../../../backend/src/schema/domain/records.py
- id: lifecycle-contract
  title: backend/src/schema/domain/lifecycle.json
  resource: ../../../backend/src/schema/domain/lifecycle.json
- id: block-compiler
  title: backend/src/schema/domain/block_compiler.py
  resource: ../../../backend/src/schema/domain/block_compiler.py
- id: segment-service
  title: backend/src/assets/domain/segment_service.py
  resource: ../../../backend/src/assets/domain/segment_service.py
- id: embedded-service
  title: backend/src/assets/domain/embedded_service.py
  resource: ../../../backend/src/assets/domain/embedded_service.py
- id: original-source
  title: backend/src/assets/domain/original_source.py
  resource: ../../../backend/src/assets/domain/original_source.py
- id: errors
  title: backend/src/schema/domain/errors.py
  resource: ../../../backend/src/schema/domain/errors.py
---

# Schema design rules and retired concepts

## Overview

Earlier schema documents described a model that the code does not have. This page names each retired
concept and its replacement, so that nobody builds from the old description. It also records the
rules that stay in force and are stated nowhere else: the temporal model, the metadata versioning
plane, the error vocabulary, the status of tiered storage, and the decision to leave probed
representation facts unversioned.

## Rules and behaviour

### Retired concepts

| Retired concept | Replacement |
|---|---|
| Identity by `(scope, grain, name)`, a placement as the key | A stable, name-independent `blockId`. `Block.namespace` is the immutable wire identifier (`backend/src/schema/domain/records.py`). |
| One polymorphic schema record | Three records: `Field`, `Block` and `BlockVersion`. Profiles, mounts and axes were removed: nothing outside the service read them. |
| `composes[]`, which flattened field sets into one list | One block compiled to one object, the value of its own namespace (`backend/src/schema/domain/block_compiler.py`). |
| `grain`, including `grain=observation` | A block `plane` (asset or segment) and a block `scope`. Scope `representation` holds the facts of one rendition, and the block's `applies_to` narrows it by media type and purpose. `is_output_contract` replaced `observation`. |
| The lifecycle `draft`, `published`, `superseded` | `blockVersion`: `draft`, `active`, `deprecated`, `archived`. `block`: `active`, `deprecated`, `archived`. `superseded` is withdrawn, because a writer may legitimately stay on an older major (`backend/src/schema/domain/lifecycle.json`). |

### Still authoritative

- **OTIO temporal model.** A `timecode` is a rational time `{value, rate}`. A `timeRange` is a
  start + duration, never start + end, each a rational time with a positive rate, and it is half-open
  `[start, end)`. A `boundingBox` is normalised to `[0, 1]`. A start and end pair cannot express an
  open range and forces every operation to derive the duration again. Segment writes check the range
  in `backend/src/assets/domain/segment_service.py`.
- **Instance metadata versioning.** Every instance value has a `MetaVersion`. The aliases
  `production` and `candidate` move between versions. The write-mode gate resolves `direct`, `gated`
  or `review` for each namespace binding and defaults to `direct`. Block config carries
  `promotionPolicy` and `aliasPolicy` (`BlockConfig` and `PromotionPolicy` in
  `backend/src/schema/domain/records.py`). Instance versioning stays apart from block versioning.
- **`SCHEMA-NNN` error codes.** Service errors are `SCHEMA-001` onward. An illegal lifecycle transition is
  `SCHEMA-059`.
- **Tiered storage is design intent and is not implemented.** A size-driven `storage` discriminator
  (`inline` or `s3`, with a `storageRef` of bucket, key, entity tag and size) was specified, and no
  code implements it. An embedded standards block that would exceed the DynamoDB item limit of
  400 KB is chunked into part rows under a budget of 300,000 bytes, and the block META row is the
  commit marker (`PART_BYTE_BUDGET` in `backend/src/assets/domain/embedded_service.py`). Anyone who
  adds large inline payloads must implement the discriminator or chunk the same way. The schema is
  unaffected by either.

### Probed representation facts are deliberately unversioned

Everything else versions: a block has majors, and an instance value has a
`MetaVersion`. The values that a representation-scope block reads out of a file do not. They are the
probe-derived technical facts of Tier 2, such as `width`, `codec`, `bitrate` and the container. They
are regenerable: running MediaInfo over the same bytes gives the same answer, so a history would
record which run of MediaInfo produced a value and not an editorial decision. Nobody asks who changed
the frame rate of a file, because the remedy is to probe again. Versioning would cost a row per probe
per representation on the plane with the highest cardinality, and the rows would hold identical values.

The boundary is narrow. Tier 1 is the technical identity that an asset presents, anchored on the
representation that the connector intake wrote. Auditable code selects it
(`select_tier1_representation` in `backend/src/assets/domain/original_source.py`), so it is a selection
and not a measurement. The instance versioning plane still applies to authored values on a
representation. The question that decides which side a value is on is: did a person or a policy decide this, or did a
tool measure it? No probe version record exists in the backend source, and a test
asserts that.

## Related

- [Blocks](blocks.md)
- [Lifecycle](lifecycle.md)
- [Compilation](compilation.md)
- [Schema overview](overview.md)
