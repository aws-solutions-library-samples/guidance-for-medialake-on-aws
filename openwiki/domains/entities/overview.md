---
type: Domain Overview
id: domain-entities
title: Entities
description: The Entities service records the people, places and other things that media is about, how they relate to each other and to assets, and the identity evidence that ties them to what appears on screen.
status: draft
owners:
- media-platform
resource_refs:
- stack:EntityServiceStack
- domain-layer:domain-entities
sources:
- id: backend-src-entities
  title: backend/src/entities
  resource: ../../../backend/src/entities
- id: entity-stack
  title: infra/stacks/entity_service_stack.py
  resource: ../../../infra/stacks/entity_service_stack.py
- id: graph-platform
  title: infra/constructs/data/neptune/graph_platform.py
  resource: ../../../infra/constructs/data/neptune/graph_platform.py
- id: route-permissions
  title: backend/src/auth/custom_authorizer/route_permissions.py
  resource: ../../../backend/src/auth/custom_authorizer/route_permissions.py
- id: deploy-config-models
  title: infra/config/models/yaml_models.py
  resource: ../../../infra/config/models/yaml_models.py
- id: entity-keys
  title: layers/shared-utilities/python/shared_utilities/entity_keys.py
  resource: ../../../layers/shared-utilities/python/shared_utilities/entity_keys.py
- id: layer-domain-entities
  title: layers/domain-entities
  resource: ../../../layers/domain-entities
---

# Entities

## Purpose

The Entities service is the system of record for the things that media is about: people, places,
organisations and any other entity type that a tenant defines in the Schema service. It stores each entity
with its metadata history, the typed links between entities and between assets and entities, and the
face and evidence records that tie a person to what appears in an asset. It also projects those records
into search, a graph and a vector index, so that pages, pickers, assistants and pipelines can find and
traverse them.

## Responsibilities

The service owns:

- entity identity, create, update, merge, Trash, restore, purge and erasure;
- the identity state machines (`identityKind`, `lifecycleState`, `verificationState`);
- versioned entity metadata, the location edit, and curated key art;
- typed relationships and the primary asset of an entity;
- the Activity history and the event outbox of every entity write;
- face indexes, face vectors, evidence bindings, keep-distinct decisions, person resolution and
  appearance rollups;
- the entity and relationship type catalogs, projected from the Schema service;
- the entity-views API: view definitions, publishing, resolution and drift checks;
- the entity search documents, relationship documents and vectors, and the entity graph in Neptune;
- place lookup and the basemap proxy for location entities.

It does not own:

| Concern | Owner |
|---|---|
| Schemas and relationship type contracts | [Schema](../schema/overview.md) |
| Assets, representations and their segments | [Assets](../assets/overview.md) |
| Searching across assets and entities | [Search](../search/overview.md) |
| Pipelines and the nodes that write entities | [Nodes](../nodes/overview.md) |
| Reviewing proposed merges and names | [Reviews](../reviews/overview.md) |
| Tenant lifecycle | [Tenants](../tenants/overview.md) |
| View templates and re-adoption | [Templates](../templates/overview.md) |

## Key concepts

| Term | Meaning |
|---|---|
| Entity | A record of one thing, with a type, a name, aliases and external ids. Its authoritative state is the `CORE` row of its partition. |
| Entity type | A schema of scope `entity`, projected into the `ENTITYTYPE#` catalog. The platform seeds `person`. |
| Metadata namespace | A schema-governed block of values on an entity, stored as an immutable version chain with `production`, `candidate` and `latest` aliases. |
| Relationship | A typed link whose contract (endpoint types, cardinality, circularity) the relationship type defines. The source is an entity or an asset. |
| Activity | The audit row of one write, which is also the outbox of its domain events. |
| Identity state | `identityKind`, `lifecycleState` and `verificationState`. Only dedicated routes change them, and each change records its authorization. |
| Merge | Marking a loser entity as merged into a survivor. The loser keeps its row so that every handed-out id still resolves. |
| Trash | A retention state for a deleted entity before it is purged. |
| Face index | A Rekognition collection that holds the face vectors of one tenant, either the default index or a custom one. |
| Evidence binding | A governed record that one piece of identifying evidence (a celebrity id, a voice handle, a knowledge-base key) belongs to one entity. |
| View definition | A document describing how the page of an entity type is composed. |
| Projection | A store that workers rebuild from DynamoDB: the search index, the vectors and the graph. |

## Architecture

```mermaid
flowchart LR
    users[Users and assistants] --> api[Entities API]
    users --> vapi[Entity views API]
    pipelines[Pipeline nodes] --> api
    api --> data[(entities-data)]
    api --> ctl[(entities-control)]
    vapi --> views[(entity-views)]
    data -- stream --> relay[Activity relay]
    relay --> bus{{Event bus}}
    bus --> workers[Projection workers]
    workers --> os[(Search and vectors)]
    workers --> nep[(Neptune graph)]
    bus --> others[Search, Notifications, Reviews]
    api --> rek[Rekognition]
```

The diagram shows the callers of the two APIs, the tables that store entities and views, the relay that
publishes the events of every committed write, and the workers that project them.

Two Lambda functions serve the HTTP API: one for `/entities` and one for `/entity-views`. The service has
workers for projection, identity, erasure and operations. See [architecture](architecture.md).

## Data model

An entity owns its core row, snapshots, metadata versions, link copies, Activity, faces, evidence, rollups
and key art in one partition of `entities-data`, keyed by tenant and entity. Catalogs, leases, purge jobs
and idempotency records live in `entities-control`. View definitions live in `entity-views`. Link counts
are not stored. See [data model](data-model.md).

## Interfaces

| Interface | Reference |
|---|---|
| HTTP API, `/entities` and `/entity-views` | [API](api.md) |
| Events | [Events](events.md) |
| Error codes | The error tables in each topic page |
| Permissions | `backend/src/auth/custom_authorizer/route_permissions.py` |

| Topic | Page |
|---|---|
| Create, update, links, primary asset, batches, write authority | [Writes](writes.md) |
| Identity states, merge, Trash, purge, erasure | [Lifecycle](lifecycle.md) |
| Activity, the event outbox, the relay, cursors | [Activity](activity.md) |
| Metadata, location, key art, lineage reads | [Metadata](metadata.md) |
| Faces, evidence, identify, person resolution, rollups | [Identity](identity.md) |
| List, search, facets, sections, semantic search, projection workers | [Browse](browse.md) |
| Graph sync, identity resolution, lineage projection, graph reads | [Graph](graph.md) |
| View definitions | [Views](views.md) |

The permissions of the service are `entities:read`, `entities:create`, `entities:update`,
`entities:delete`, `entities:restore`, `entities:purge`, `entities:link` and `entities:transition`; the
face permissions `entities.faces:attach`, `:read`, `:remove` and `:identify`; the evidence permissions
`entities.evidence:attach`, `:read` and `:remove`; the keep-distinct permissions
`entities.match-exclusions:create`, `:read` and `:remove`; `entities.activity:read`;
`entities.metadata:promote` and `entities.metadata:rollback`; the platform permissions
`platform.faces:read` and `platform.faces:manage`; and `entity-views:create`, `:update`, `:publish`,
`:delete`, `:list` and `:read`. The lineage and provenance reads use `assets:read`.

## Configuration

| Key | Default | Effect |
|---|---|---|
| `entities.storage.removal_policy` | `destroy` | Removal policy of both entity tables (`destroy`, `retain` or `snapshot`). |
| `entities.storage.deletion_protection` | `false` | DynamoDB deletion protection. |
| `entities.storage.pitr_recovery_days` | `30` | Point-in-time recovery window (1 to 35). |
| `entities.trash.auto_purge_enabled` | `true` | Purge Trash entries when due. When false, the sweeper and the overdue alarm are not deployed. |
| `entities.trash.retention_days` | `30` | Days in Trash (1 to 3650). It is also shown in the UI configuration as `ui.entityTrashRetentionDays`. |
| `entities.trash.sweep_interval_minutes` | `60` | How often the sweeper looks for due entries. |
| `entities.trash.overdue_alarm_minutes` | `120` | Overdue alarm threshold. It must exceed the sweep interval. |
| `entities.trash.stuck_alarm_minutes` | `60` | Stuck purge alarm threshold. |
| `entities.alarms.relay_pending_age_minutes` | `15` | Pending Activity alarm. |
| `entities.alarms.relay_iterator_age_minutes` | `5` | Relay stream lag alarm. |
| `entities.alarms.batch_rejected_percent` | `25` | Share of rejected batch operations that alarms. |
| `entities.alarms.count_drift_sample_per_tenant` | `50` | Entities per tenant that the drift check compares. |
| `faces.*` | See [identity](identity.md) | Face storage and unattended identity behaviour. |
| `neptune.profile` and sizing fields | `dev` | The Neptune Serverless cluster: `dev`, `production` or `custom`. |

The runtime reads `ENTITIES_DATA_TABLE_NAME`, `ENTITIES_CONTROL_TABLE_NAME`, `ENTITY_VIEWS_TABLE_NAME`,
`NEPTUNE_ENDPOINT`, `NEPTUNE_PORT`, `ENTITY_CURSOR_SECRET_ARN`, `ACTIVITY_RELAY_GRACE_SECONDS`,
`ENTITY_TRASH_RETENTION_DAYS` and `LOCATION_MAP_NAME`.

## Dependencies

| Dependency | Use |
|---|---|
| DynamoDB | The three tables. |
| EventBridge, SQS | Event delivery and worker queues. |
| OpenSearch | Search documents, Activity, vectors. |
| Neptune | The graph projection. |
| Rekognition | Face detection, indexing, search and collection management. |
| Bedrock | Titan Text Embeddings V2 for entity vectors, and the model call of AI view generation. |
| Amazon Location Service | Place lookup and maps. |
| Secrets Manager | The cursor-signing key. |
| [Schema](../schema/overview.md) | Compiled artifacts and write-mode policy, read through a SigV4 client. |
| [Pipelines](../pipelines/overview.md) | Verification of a node run before a write is trusted. |
| [Assets](../assets/overview.md) | Asset snapshots for link documents, and the identity segment lane for rollups. |
| [Tenants](../tenants/overview.md) | Tenant lifecycle events and deletion requests. |
| [Templates](../templates/overview.md) | Source-template currency and archetypes for entity views. |
| [Search](../search/overview.md) | Content-index naming and the tenant `entities` index. |

## Security and tenancy

- **Tenant keys.** Every record is keyed under the caller's tenant, and the tenant comes from the request
  context, never from the body. Key segments reject `#`, so an identifier cannot forge another key.
- **Projections.** Search reads add the tenant filter. The k-NN filter sits inside the query, so `k` counts
  one tenant's entities. The graph payload has no property bag, so `tenantId` never reaches the wire.
  Cursors are signed and bound to the caller and filters.
- **Face data.** A face collection is derived per tenant from the tenant id and a hash. The service holds the
  only `IndexFaces` call site, and its request role cannot delete vectors. Storage is gated by deployment
  flags that default to the restrictive reading when absent. See [identity](identity.md).
- **Identity decisions.** `human_confirmed` needs a human decision. A merge refuses service principals other
  than the Review Service. Pipeline write authority needs a verified run and a `service` principal.
- **Platform routes.** The face-index management routes act on a tenant named in the path. They need
  `platform.faces:*` permissions that a tenant-wide `*:*` grant does not satisfy, and each handler checks the
  permission again.
- **Read-time access.** Activity and provenance reads apply the caller's permissions in the query. Objects the
  caller cannot read return as placeholders or `redacted` stubs with the edges intact.
- **Trash and purge.** Restoring is an Editor act. Anything permanent needs `entities:purge`, which only
  administrators hold. A purge removes every projection and verifies their removal before it deletes the
  entity's `CORE` row.
- **Deletion.** The retention sweeper and the erasure worker are the only principals that delete face
  vectors or collections.

## Limits

| Limit | Value | Page |
|---|---|---|
| Metadata version size | 256 KB | [Metadata](metadata.md) |
| Metadata namespaces per entity | 32 | [Metadata](metadata.md) |
| Transaction | 100 items, 4 MB | [Writes](writes.md) |
| Batch operations | 100 per request, 1 MB, 20-second start budget | [Writes](writes.md) |
| Bulk delete | 100 identifiers | [Lifecycle](lifecycle.md) |
| List page size | Default 50, at most 100 | [Browse](browse.md) |
| Graph response | Depth 5, 500 nodes, 25 edges per node | [Graph](graph.md) |
| Custom face indexes per tenant | 10 | [Identity](identity.md) |
| Key-art image | 2 MiB | [Metadata](metadata.md) |
| Trash retention | 30 days by default | [Lifecycle](lifecycle.md) |

## Operations

- The Activity relay, the count-drift check, the purge saga and the restore cutover have runbooks:
  `openwiki/runbooks/runbook-entity-activity-relay.md`, `openwiki/runbooks/runbook-entity-count-drift.md`,
  `openwiki/runbooks/runbook-entity-purge.md` and `openwiki/runbooks/runbook-entity-restore-cutover.md`.
- A direct invocation of `project_read_plane` rebuilds a tenant's relationship documents from the forward
  `REL#` rows, or repairs its primary assets.
- `scripts/validate-restore-cutover.py` checks a restored environment before cutover.
- Alarms cover relay lag, pending Activity, count drift, batch rejection, purge progress, lineage lag, view
  drift and face-index provisioning. See [architecture](architecture.md).
- Every worker queue has a dead-letter queue with a depth alarm.

## Related

- [Data model](data-model.md)
- [Writes](writes.md)
- [Lifecycle](lifecycle.md)
- [Activity](activity.md)
- [Metadata](metadata.md)
- [Identity](identity.md)
- [Browse](browse.md)
- [Graph](graph.md)
- [Views](views.md)
- [Story places, characters and depictions](narrative.md)
- [Events](events.md)
- [Architecture](architecture.md)
- [API](api.md)
- [Entity graph](../../concepts/entity-graph.md)
- [Provenance](../../concepts/provenance.md)
- [Metadata versioning](../../concepts/metadata-versioning.md)
- [Tenancy](../../concepts/tenancy.md)
