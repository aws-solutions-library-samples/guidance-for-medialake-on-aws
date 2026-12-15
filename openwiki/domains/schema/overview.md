---
type: Domain Overview
id: domain-schema
title: Schema
description: "The Schema service defines the shape of metadata: fields, blocks and their versions, profiles and mounts, and the contracts that other services validate, index and search against."
status: draft
owners:
- media-platform
resource_refs:
- stack:SchemaServiceStack
- domain-layer:domain-schema
sources:
- id: backend-src-schema
  title: backend/src/schema
  resource: ../../../backend/src/schema
- id: schema-stack
  title: infra/stacks/schema_service_stack.py
  resource: ../../../infra/stacks/schema_service_stack.py
- id: schema-construct
  title: infra/constructs/domain/schema_service.py
  resource: ../../../infra/constructs/domain/schema_service.py
- id: route-permissions
  title: backend/src/auth/custom_authorizer/route_permissions.py
  resource: ../../../backend/src/auth/custom_authorizer/route_permissions.py
- id: lifecycle-contract
  title: contracts/schema/lifecycle.json
  resource: ../../../contracts/schema/lifecycle.json
- id: schema-openapi
  title: docs/api/schema.yaml
  resource: ../../../docs/api/schema.yaml
---

# Schema

## Purpose

The Schema service is the registry that says what metadata may look like in Media Lake. It stores
reusable field definitions, groups them into versioned blocks, and composes blocks into profiles
that apply to assets, entities, collections and relationships. From those records it compiles the
artifacts that writers validate against, the mappings that the content indexes apply, and the
capabilities document that clients read to learn which keys exist and what each key supports.

## Responsibilities

The service owns:

- the field registry: one definition of each metadata value, its type, constraints and search
  capabilities, shared by every block that references it;
- blocks: a named set of fields with an immutable namespace, plane and scope, and their majors
  with the draft, active, deprecated and archived lifecycle;
- governance of instance metadata per block: versioning, write mode and alias policy;
- axes, profiles and mounts: which blocks a kind of asset carries, at which path and major;
- composition: resolving a set of profiles to one compiled artifact and validating an instance
  against it;
- the per-tenant capabilities document and the content-index mapping of every block;
- the platform catalog: the system fields, blocks, profiles and axis that every tenant reads;
- the events that announce block lifecycle changes and mount removals.

It does not own:

| Concern | Owner |
|---|---|
| Storing metadata values on assets and validating each write | [Assets](../assets/overview.md) |
| Entity types, links and the entity read plane built from block events | [Entities](../entities/overview.md) |
| Creating and applying the content indexes and their mappings | [Indexes](../indexes/overview.md) |
| Search profiles that bind to blocks and fields | [Search](../search/overview.md) |
| Packaging schemas as templates and importing them | [Templates](../templates/overview.md) |
| Who may read or write metadata namespaces | [Permissions](../permissions/overview.md) |

## Key concepts

| Term | Meaning |
|---|---|
| Field | One metadata value definition with a type, constraints, unit and capability floor. A field has no version and no name of its own. |
| Block | A reusable set of fields. Its `namespace` is the immutable wire identifier. |
| Major | One version of a block. A mount pins a major. Its status is `draft`, `active`, `deprecated` or `archived`. |
| Plane | Where a block's values live: `asset` or `segment`. A block has exactly one, and it never changes. |
| Scope | What a block describes: `asset`, `representation`, `entity`, `collection` or `relationship`. |
| Mount | The placement of a block at a path of a profile, pinned to a major. |
| Profile | A set of mounts, selected by the value of an axis. |
| Axis | A classification dimension, such as the media type. An exclusive axis carries one value per instance. |
| Composition | The compiled result of a set of profiles: one JSON Schema artifact. |
| Block config | Per-block governance of instance metadata versioning. |
| System catalog | The platform's own records, stored once and visible to every tenant. |
| Origin | `system` for a platform record, `tenant` for a tenant record. |

## Architecture

```mermaid
flowchart LR
    clients[Clients and services] --> api[Schema API]
    api --> table[(schema table)]
    api --> outbox[(schema-outbox table)]
    outbox --> sweep[Outbox sweep]
    sweep --> bus{{Event bus}}
    api --> bus
    seeder[Catalog seeder] --> table
    seeder --> outbox
    table -- stream --> relay[Name-history relay]
    relay --> bus
    bus --> remover[Path-removal recorder]
    remover --> table
    bus --> consumers[Assets, Entities, Indexes]
```

The diagram shows the API and the catalog seeder writing to the schema table, the outbox that
carries each event to the bus, and the workers that read the table stream and the bus.

One Lambda function serves every route under `/schemas`. The workers below surround it. See
[architecture](architecture.md) for triggers and stores.

## Data model

The service stores its records in one table, partitioned by
tenant. The platform catalog lives in the `SYSTEM` partition and is merged into every tenant's
reads.

```mermaid
erDiagram
    AXIS ||--o{ SCHEMA_PROFILE : selects
    SCHEMA_PROFILE ||--o{ MOUNT : contains
    BLOCK ||--o{ BLOCK_VERSION : "has majors"
    BLOCK ||--o| BLOCK_CONFIG : governs
    BLOCK ||--|| NAMESPACE_CLAIM : reserves
    MOUNT }o--|| BLOCK_VERSION : "pins a major"
    BLOCK_VERSION }o--o{ FIELD : references
    SCHEMA_PROFILE ||--o{ PATH_REMOVAL : records
    FIELD {
        string field_id "fld-uuid"
        string type
        string origin
        boolean immutable
    }
    BLOCK {
        string block_id "blk-uuid"
        string namespace
        string plane
        string scope
        string status
        int latest_major
        int revision
    }
    BLOCK_VERSION {
        string block_id
        int major
        string status
        string content_hash
    }
    BLOCK_CONFIG {
        boolean versioning_enabled
        string alias_policy
        int revision
    }
    MOUNT {
        string mount_id "mnt-uuid"
        string path
        int major
        string cardinality
    }
    SCHEMA_PROFILE {
        string profile_id "prf-uuid"
        string axis_value
        int revision
    }
    AXIS {
        string axis_id "axs-uuid"
        boolean exclusive
    }
    NAMESPACE_CLAIM {
        string namespace
        string block_id
    }
    PATH_REMOVAL {
        string profile_id
        string mount_id
        int profile_revision
    }
```

The diagram shows how profiles reach blocks through mounts, how a block owns its majors and
config, and which records hold a namespace and a mount removal. The key layout and the record
attributes are in [data model](data-model.md).

## Interfaces

| Interface | Reference |
|---|---|
| HTTP API, `/schemas` | [API](api.md) |
| Events | [Events](events.md) |
| Fields | [Fields](fields.md) |
| Blocks, config, presentation and copies | [Blocks](blocks.md) |
| Major lifecycle and publish | [Lifecycle](lifecycle.md) |
| Profiles, mounts and composition | [Profiles and composition](profiles.md) |
| Artifacts, mappings and capabilities | [Compilation](compilation.md) |
| Platform catalog and crop lanes | [Catalog](catalog.md) |
| Permissions | `backend/src/auth/custom_authorizer/route_permissions.py` |

Every route is served at `/v1/schemas/...` and answers with the standard response envelope unless
a topic page says otherwise. The service uses these shared conventions:

- Wire bodies use camelCase. Request models forbid unknown keys, so a misspelt key is a `400`.
- List routes page with an offset cursor. `pageSize` defaults to 50 and is clamped to 200. A
  value of `0`, a negative number or a non-integer is a `422`. A cursor that does not decode is a
  `400`. A page ends with `hasMore: false` and a null `nextCursor`.
- List routes read the whole partition, filter and sort in memory, then slice the page. A
  `sort` key may carry a `-` prefix, and ties break on the record identifier.
- `GET` of a field, block, block config and profile returns an `ETag`, as does a composition
  resolve. Profile, mount and block-config writes require `If-Match`. Block and field `PATCH`
  accept it. See [blocks](blocks.md) and [profiles and composition](profiles.md).

## Configuration

The service has no deploy-configuration block. The functions read these environment variables.

| Variable | Used by | Meaning |
|---|---|---|
| `SCHEMA_TABLE_NAME` | API, seeder, path-removal recorder | Name of the schema table. |
| `OUTBOX_TABLE_NAME` | API, seeder | Name of the schema outbox table. When it is unset, a write is a plain single write and records no event. |

The table is `{prefix}-{env}-schema`, with global indexes `GSI1` and `GSI2`, a stream of new
images, and a time-to-live attribute named `ttl`. The outbox is `{prefix}-{env}-schema-outbox`.

## Dependencies

| Dependency | Use |
|---|---|
| DynamoDB | The schema table and the schema outbox table. |
| EventBridge app bus | Publishes block, mount and rename events, and delivers `PathRemovalRequested` to the recorder. |
| API Gateway and the custom authorizer | Authenticate callers and map each route to a permission. |
| `shared_utilities` | Outbox, name-history relay, content-mapping derivation, request context and purposes vocabulary. |

The service makes no calls to other services. Other services call it. [Assets](../assets/overview.md)
resolves a namespace to its governance and artifact, [Entities](../entities/overview.md) projects
entity and relationship types, [Indexes](../indexes/overview.md) reads `GET /schemas/mappings`,
and [Templates](../templates/overview.md), [Config](../config/overview.md) and
[Prompts](../prompts/overview.md) read blocks and artifacts.

## Security and tenancy

- Every record is stored under its tenant's partition. A read returns the tenant's records and the
  unshadowed `SYSTEM` records. A tenant never reads another tenant's partition.
- A system record is writable only by a caller with platform authority: a `default`-tenant
  principal holding `platform.schemas:admin`. Any other caller who edits a system field, block,
  profile or version receives `403` `SCHEMA-007`. An edit by a platform caller lands in the `SYSTEM`
  partition, not in the caller's own.
- A caller who supplies an identifier without platform authority gets a tenant record. A supplied
  identifier must be a prefixed UUID. A readable slug is `SCHEMA-040`.
- A system block may not reference a tenant-origin field (`SCHEMA-062`). The check runs at publish.
- A tenant cannot claim a namespace that the platform owns (`SCHEMA-043`).
- Transitioning `versioningEnabled` or `promotionPolicy.writeMode` on a block config needs the
  tenant-plane `schemas:admin` permission in addition to `schemas:update`.
- The catalog seeder's IAM policy limits every action on the schema table to the `TENANT#SYSTEM` partition.
- `GET /schemas/blocks/{blockId}/dependents` on a system block lists no tenant-origin field names.

| Permission | Routes |
|---|---|
| `schemas:read` | Every `GET`, the two composition routes and `GET /schemas/mappings`. |
| `schemas:create` | `POST` of fields, blocks, axes and profiles; draft creation; block copy. |
| `schemas:update` | Every `PATCH`, mount create and delete. |
| `schemas:publish` | Publishing a major. |
| `schemas:deprecate` | Deprecating a major. |
| `schemas:archive` | Archiving a major. |
| `schemas:admin` | Changing versioning or write mode on a block config. |
| `assets:update` | `POST /schemas/reframe-crop-lanes`. |

## Limits

| Limit | Value |
|---|---|
| Records of one type read for a list, per tenant partition | 2000, above which a list is `SCHEMA-066` |
| Records of one type read for a list, from the system partition | 500, above which a list is `SCHEMA-066` |
| `pageSize` | Default 50, at most 200 |
| Majors of one block read from a tenant or the system partition | 2000, above which a list is `SCHEMA-066` |
| Profiles in one composition request | 24 |
| Fields mapped into one content-index family | 12000 in total; see [lifecycle](lifecycle.md#field-budget) |
| Presentation payload | 32 KiB, with string, list and pointer bounds; see [blocks](blocks.md) |
| Keyword mapping `ignore_above` | 256 |
| `capabilities` cache lifetime | 60 seconds, private |
| Path-removal queue | Batch of 10, visibility timeout 360 seconds |

## Operations

- **Outbox.** The sweep runs every minute and publishes rows older than one minute. Alarms fire on
  a stuck row, on the age of the oldest pending row and on sweep errors, all with
  `service=schema-outbox-sweep`. The mechanism is the one in `openwiki/runbooks/runbook-asset-outbox.md`.
- **Catalog changes.** The seeder runs as a custom resource of the pipeline hydration stack, so it
  runs at the end of a deployment. A fingerprint of the catalog and of the seeder code decides
  whether a deployment re-runs it. The procedure is in
  `openwiki/runbooks/runbook-schema-catalog-changes.md`; see [catalog](catalog.md).
- **Path removals.** The recorder writes one row per removed mount. It edits no index.
- **Health.** `GET` `/schemas/health` checks that the schema table is reachable. It needs
  `platform.observability:read`.
- **Metric.** `ReframeCropLaneCreated` counts custom crop lanes created.

## Related

- [API](api.md)
- [Events](events.md)
- [Architecture](architecture.md)
- [Data model](data-model.md)
- [Seeded narrative types and field summaries](narrative-types.md)
- [Assets](../assets/overview.md), [Entities](../entities/overview.md), [Indexes](../indexes/overview.md)
- [Collection types](../collections/types.md), which bind a block of scope `collection` and validate against its compiled artifact
- `openwiki/runbooks/runbook-schema-catalog-changes.md`
