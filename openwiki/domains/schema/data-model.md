---
type: Domain Topic
title: Schema data model
description: The records of the Schema service, how the schema table keys them, and how the
  platform catalog and the outbox are stored.
status: draft
owners:
- media-platform
sources:
- id: schema-records
  title: backend/src/schema/domain/records.py
  resource: ../../../backend/src/schema/domain/records.py
- id: schema-constants
  title: backend/src/schema/infra/constants.py
  resource: ../../../backend/src/schema/infra/constants.py
- id: schema-repository
  title: backend/src/schema/infra/record_repository.py
  resource: ../../../backend/src/schema/infra/record_repository.py
- id: schema-vocabulary
  title: backend/src/schema/domain/vocabulary.py
  resource: ../../../backend/src/schema/domain/vocabulary.py
- id: schema-stack
  title: infra/stacks/schema_service_stack.py
  resource: ../../../infra/stacks/schema_service_stack.py
---

# Schema data model

## Overview

The service keeps every record in one DynamoDB table named `schema`, with one partition per tenant.
An identifier is the key: a field, block, profile or axis resolves with one read. The seeded
platform catalog lives in the `TENANT#SYSTEM` partition. A read for a tenant returns the tenant's
records and the system records that the tenant has not shadowed with a record of the same
identifier. The repository is `backend/src/schema/infra/record_repository.py`.

## Rules and behaviour

### Records

| Record | Identity | Main attributes |
|---|---|---|
| `Field` | `fld-` and a UUID | `type`, `constraints`, `unit`, `capability_floor`, `origin`, `owner_tenant_id`, `immutable`, `referenced_by_published_majors`, `revision` |
| `Block` | `blk-` and a UUID | `namespace`, `plane`, `scope`, `origin`, `status`, `display_name`, `description`, `is_output_contract`, `extension_slot`, `latest_major`, `presentation`, `variant_of`, `supersedes`, `superseded_by`, `name_revision`, `revision` |
| `BlockVersion` | block identifier and major | `status`, `fields` (references), `field_snapshot`, `granularity_policy`, `relationship`, `key_policy`, `content_hash`, `published_at` |
| `BlockConfig` | block identifier | `versioning_enabled`, `promotion_policy`, `alias_policy`, `revision` |
| `Mount` | `mnt-` and a UUID | `block_id`, `major`, `kind`, `path`, `parent_block_id`, `slot_name`, `cardinality`, `purposes`, `required`, `tightenings`, `revision` |
| `SchemaProfile` | `prf-` and a UUID | `axis_id`, `axis_value`, `assignment`, `display_name`, `origin`, `revision` |
| `Axis` | `axs-` and a UUID | `exclusive`, `assignment`, `values`, `fallback_value`, `origin` |

A `BlockVersion` holds references to fields by identifier and the wire name that the block gives
each field. A draft holds an empty `field_snapshot`. Publishing writes the resolved field records
into `field_snapshot` and the hash of the references and snapshot into `content_hash`.

The `PromotionPolicy` of a block config has `write_mode` (`direct`, `gated` or `review`, default
`direct`), `confidence_threshold`, `require_compliant` and `require_distinct_promoter`.
`versioning_enabled` defaults to true. A block with no stored config reads as these defaults.

`revision` is a storage counter on fields, blocks, block configs, profiles and mounts. Every
repository write to the record increments it, and a guarded write conditions on the value read. A
record written without the attribute reads as 0.

A `Mount` has `kind` `path` or `slot`. A path mount carries an authored path, and the empty path
is the root. A slot mount binds to the extension slot of a parent block and has a derived path.

### Keys

| Row | `SK` |
|---|---|
| Field | `FIELD#{fieldId}` |
| Block | `BLOCK#{blockId}` |
| Block major | `BLOCK#{blockId}#MAJOR#{paddedMajor}` |
| Block config | `BLOCK#{blockId}#CONFIG` |
| Profile | `PROFILE#{profileId}` |
| Path mount | `PROFILE#{profileId}#MOUNT#{path}` |
| Slot mount | `PROFILE#{profileId}#SLOT#{parentBlockId}#{slotName}#{blockId}` |
| Axis | `AXIS#{axisId}` |
| Namespace claim | `NSCLAIM#{namespace}` |
| Path removal | `PATHREMOVAL#{profileId}#{mountId}#{profileRevision}` |
| Name revision | `NAMEREV#{kind}#{resourceId}#{revision}` |
| Name tombstone | `TOMBSTONE#{kind}#{resourceId}` |

`PK` is `TENANT#{tenantId}`. The major is zero-padded to five digits so that a prefix query returns
a block and its majors in numeric order. A path mount keys on its path, not its block, so two
blocks at one path cannot both be stored. Every key is built from the templates in
`backend/src/schema/infra/constants.py`.

| Index | Key | Use |
|---|---|---|
| `GSI1` | `GSI1PK` is `TENANT#{tenantId}#TYPE#{type}` and `GSI1SK` is `STATUS#{status}#NAME#{name}` | List the records of one type, optionally by status. |
| `GSI2` | `GSI2PK` is `TENANT#{tenantId}#NS#{namespace}` and `GSI2SK` is `BLOCK` or `MAJOR#{paddedMajor}` | Resolve a namespace to its block. |

A status change rewrites `GSI1SK` in the same update, so a record is listed under its current
status.

### Writes

- A namespace claim is a conditional put on the `NSCLAIM#` row. A second block at the same
  namespace in one tenant is `SCHEMA-043`. A tenant claim of a namespace that the system
  partition already holds is also `SCHEMA-043`. The check of the system partition is a read
  before the put.
- A supplied field identifier is a conditional put. A duplicate is `SCHEMA-042`.
- A guarded write on a block, field, block config or profile conditions on `revision`. A lost
  condition is `SCHEMA-060`, or `SCHEMA-063` for a block version.
- A write that announces an event is one `TransactWriteItems` of the record and its outbox rows.
  See [events](events.md).

### Catalog reads

A list reads one record type from the tenant partition and from the system partition. Both reads
follow `LastEvaluatedKey` to the end. A tenant read stops with `SCHEMA-066` above 2000 records,
and a system read above 500. The majors of a block are the exception: both reads use 2000. A record of the tenant with the same identifier as a system record
replaces it. A row found in the system listing under another partition key is skipped.

A lookup of the children of a record, such as the majors of a block, reads the caller's partition
first and the system partition only when the caller's holds no rows. A profile's mounts are read
from the partition that holds the profile.

### Stores

| Store | Content | Writers |
|---|---|---|
| `{prefix}-{env}-schema` | All records, claims, path removals and name history | API, seeder, path-removal recorder |
| `{prefix}-{env}-schema-outbox` | Events recorded with a change and not yet published | API, seeder; the sweep deletes rows |

The schema table has a stream of new images, read by the name-history relay. The table declares
a time-to-live attribute `ttl`. The repository sets no `ttl` value on any row. The
`DEPENDENT#` row type and its three repository methods have no caller; the dependency queries
read the mounts.

## Related

- [Overview](overview.md)
- [Lifecycle](lifecycle.md)
- [Profiles and composition](profiles.md)
- [Events](events.md)
