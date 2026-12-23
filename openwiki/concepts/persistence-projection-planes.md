---
type: Platform Concept
title: Persistence and Projection Planes (Observed)
description: Domain CDK constructs create multiple DynamoDB tables, not one universal single-table model.
status: stable
generated: { by: "kiro", at: "2026-11-17T21:20:04.178Z" }
verified:
  - by: process:validate-okf
    at: 2026-09-03T00:00:00+00:00
  - by: process:okf-quality-audit
    at: 2026-09-06T21:36:00+00:00
  - by: process:okf-quality-audit
    at: 2026-09-07T20:01:32+00:00
  - by: openwiki/0.7.1
    at: 2026-12-05T16:04:41.430Z
sources:
  - id: infra-constructs-data
    title: infra/constructs/data
    resource: ../../infra/constructs/data
  - id: infra-stacks-data-plane-stack-py
    title: infra/stacks/data_plane_stack.py
    resource: ../../infra/stacks/data_plane_stack.py
  - id: backend-src-indexes
    title: backend/src/indexes
    resource: ../../backend/src/indexes
  - id: backend-src-search
    title: backend/src/search
    resource: ../../backend/src/search
  - id: backend-src-entities-workers
    title: backend/src/entities/workers
    resource: ../../backend/src/entities/workers
  - id: backend-src-assets-workers
    title: backend/src/assets/workers
    resource: ../../backend/src/assets/workers
  - id: openwiki-source-72ae780d85fe29324dd27a7d
    resource: repo://backend/src/entities/api/routes/entity_facets.py
  - id: openwiki-source-319b5a9eb7fa04b10d02164d
    resource: repo://backend/src/entities/api/routes/list_entities.py
  - id: openwiki-source-9f22b6caf0a9778f5aa335fa
    resource: repo://backend/src/entities/infra/search_gateway.py
id: concept-persistence-projection-planes
owners:
- media-platform
resource_refs:
- service:dynamodb
- service:opensearch
- service:neptune
- service:s3
relationships:
- type: relates_to
  target: domain-indexes
  evidence: extracted
- type: relates_to
  target: domain-search
  evidence: extracted
- type: relates_to
  target: domain-entities
  evidence: extracted
provenance:
  extracted:
  - Infra creates DynamoDB tables across domain constructs; domain concepts enumerate table_name values
    found in each service stack.
  - infra/constructs/data/search_platform.py and opensearch/provisioner implement OpenSearch infrastructure/provisioning.
  - infra/constructs/data/neptune/graph_platform.py implements the Neptune Serverless graph cluster.
  - Asset/entity/schema/template/agent/pipeline workers contain explicit indexing/projection handlers.
  inferred: []
---

# Persistence and Projection Planes (Observed)

## DynamoDB source-of-record tables

Domain CDK constructs create multiple DynamoDB tables, not one universal single-table model.
Per-domain concepts list `table_name=` values found in the service stack. Key shapes must be read
from that domain's repository/key code; the tenancy concept documents shared system partitions and
tenant-key variants.

## OpenSearch projections

`search_platform.py` and the OpenSearch provisioner create/manage search infrastructure. The
Indexes domain owns index/vector route lifecycle APIs. Assets, entities, schemas, templates,
agents, pipelines and collections have projection/indexing workers. Search is therefore a derived
read plane; source-of-record semantics remain in domain stores.

## Neptune graph plane

`graph_platform.py` provisions a Neptune Database Serverless cluster sized from the environment's
`neptune` block in deploy-config.yaml (profiles `dev`, `production`, `custom`). Entity workers
include `graph_sync`, `lineage_projector`, identity/rollup/read-plane projections and graph
traversal APIs. The graph is not written by only one worker. Entity embeddings are NOT in the graph:
they are an OpenSearch k-NN projection (`entities-vectors-0001`).

## S3/object planes

Pipeline documents/artifacts, media content, playback journals and generated assets use S3-backed
stores. Exact bucket ownership and retention belong to the creating CDK construct; do not infer one
bucket topology from old architecture diagrams.

## Consistency model

Projection workers and EventBridge/stream/queue wiring imply asynchronous convergence for many
OpenSearch/Neptune views. A successful source write does not by itself prove the corresponding
projection is current; inspect worker health/DLQs and projection revision fields.

## Pattern anatomy

### Repository pattern (17 domains)

Every table-owning Python domain has a package-local repository module (for example, `backend/src/assets/infra/repositories.py`) with one primary
`<Domain>Repository` class (pipelines has two: Pipeline + Execution); conflict/not-found
conditions are **module-level typed exceptions beside the repository** (e.g. assets'
`LocptrConflict`/`HashclaimConflict`, dashboard's `VersionConflictError`/`PointerExistsError`).
Constructors take the table name explicitly (env read at module scope in routes); several (teams)
also take `tenant_id` so every method is tenant-bound by construction.

### Key construction — three coexisting styles

1. **Shared helpers** (`shared_utilities/tenant_keys.py`) — teams/users/permission-sets/API-keys
   families; used by 6 domains (agents, auth, dashboard, reviews, schema, templates).
2. **Domain key modules** — assets' `backend/src/assets/infra/keys.py` (the richest: asset partition SK families +
   lookup partitions), nodes' `SYSTEM#NODES` constants, schema's `PK_SYSTEM`.
3. **Inline f-strings** in repositories (the majority by volume — the `TENANT#{t}#RESOURCE#{id}`
   forms surveyed in the tenancy concept).

### GSI convention

Numbered overloaded indexes: `GSI1PK/SK` (94/86 uses) through `GSI4` (≈10). GSI1 is the
list-access workhorse (e.g. tenant-scoped listing partitions like `TENANT#{t}#TEAMS`).

### Decimal handling

`floats_to_decimal` recursively converts floats before writes (boto3 rejects floats and raises on
the **first** one, arbitrarily deep — a single fractional default can blow up a `put_item`). Used
by 6 domains (entities, indexes, nodes, prompts, schema, templates); entities pins the geoPoint
coordinate case with a dedicated regression test.

### Where tenant scoping happens

- Repositories scope every key by the tenant id taken from the request context and built with the
  `tenant_keys` helpers. That is where tenant scoping is applied.
- `tenant_guard.validate_tenant_pk` (a PK check) is in `shared_utilities` but is not called from
  production code. There is no route-level tenant decorator: routes take the tenant from
  `get_current_context()` (the old `enforce_tenant_isolation` decorator was deleted on
  2026-12-22).

## Entity browse and count planes

Entity rows are owned by the `entities-data` table, one partition per entity. That table has no
tenant-wide listing, so the entities list does not read DynamoDB: browse and free-text search
both read the tenant-filtered OpenSearch entity projection, apply every filter before paging, and
page browse with a signed `search_after` cursor bound to the caller and the filters. Browse is
sorted by `updated_at` descending, then `entity_id` ascending, and the cursor carries both. Lists
are therefore eventually consistent with writes; reads of one entity by id stay on DynamoDB.

Deleted and purging entities are hidden from browse and search unless a status is requested. A
trashed entity keeps a minimal search document (name, type, status, `deleted_at`, `purge_at`,
`created_by`, no embedding) so Trash can be listed and searched by name. A purging entity has no
document. An unanswerable index returns `503 SEARCH_UNAVAILABLE`, never an empty list.

Tenant total and per-type heading counts come from the same projection in one size-zero
aggregation. It excludes deleted, draft and merged records, keeps records without a lifecycle
field, and refuses a timed-out, partly failed, malformed or incomplete answer rather than
returning zero (`backend/src/entities/api/routes/list_entities.py`,
`backend/src/entities/infra/search_gateway.py`).

### Entity metadata fields: filter, sort and counts

The entity projection is shared by every tenant, so an entity type's own metadata fields are not
mapped one per path. Each document carries a fixed nested list, `metadata_fields`, of
`{k, s, l, n, b}` rows: `k` is the field name in the type's namespace (its `source_schema_id`),
`s` a string value and `l` the same lowercased (the sort key), `n` a number and `b` a boolean
(`backend/src/entities/domain/metadata_fields.py`). The mapping never changes when a type is
authored, and `nested` keeps a row's name with its value, so `country=France` cannot match a
document whose `region` is France. The indexer writes every top-level scalar (and list of
scalars) in the type's namespace, skipping objects such as a geo point and strings over 256
characters, up to 200 rows. `name_sort` is the lowercased name, so a name sort is
case-insensitive. Revision 4 of the entity projection added both.

The schema decides what may be queried. `GET /entities` takes `field.<name>=<value>` (repeat it
for OR; fields AND) and `sort=[-]name|createdAt|updatedAt|field.<name>`. A field filter or field
sort needs one `type`, and the field must be `filterable` (or `sortable`) in that type's compiled
capabilities (or, for the seeded system types that have no V2 block, in the Schema Service's
capabilities document; entity attributes such as `name` and `identityKind` are never fields); anything else is a 400 that names the field, and an unresolvable schema is a 503
`SCHEMA_UNAVAILABLE`. Field queries apply before paging, the cursor is bound to them, and a
document without the sorted field comes last in either direction. `GET /entities/facets?type=`
adds the type's filterable and sortable fields with up to 50 values each, counted in entities;
a field's own selection does not narrow its own counts. `matching` is the total under every
selection (`backend/src/entities/api/routes/entity_query.py`,
`backend/src/entities/api/routes/entity_facets.py`).

## Related

* relates to [Indexes Domain](../domains/indexes/overview.md)
* relates to [Search Domain](../domains/search/overview.md)
* relates to [Entities Domain](../domains/entities/overview.md)

## Examples

A tenant-partitioned item in the composite-SK style (key shapes verified in
`tenant_keys.py` and the teams/me repositories; see the key-style inventory
above for the two other styles):

```json
{
  "PK": "TENANT#t-0a1b2c3d",
  "SK": "TEAM#team-123#MEMBER#user-789",
  "GSI1PK": "TENANT#t-0a1b2c3d#USER#user-789",
  "GSI1SK": "TEAM#team-123",
  "entity_type": "team_membership",
  "created_at": "2026-09-04T12:00:00Z",
  "version": 1
}
```

Numeric attributes cross the boundary through `floats_to_decimal` (DynamoDB
rejects Python floats); reads convert back at the repository edge.

## How to apply — repository construction (verified shape)

Repositories are constructed per request with the table name from env and the tenant id from
context (verified: `TeamsRepository(TABLE_NAME, tenant_id)` in `teams/api/routes/create_team.py`);
keys come from the shared helpers, never hand-concatenated (AGENTS rule 11):

```python
from shared_utilities.tenant_keys import team_keys   # helpers reject empty tenant ids

repo = TeamsRepository(os.environ["TEAMS_TABLE_NAME"], ctx.tenant_id)
pk, sk = team_keys(ctx.tenant_id, team_id)           # -> ("TENANT#<tenant>#TEAM#<team>", "METADATA")
item = {**model.to_item(), "PK": pk, "SK": sk}
```

Write paths pass numeric attributes through `floats_to_decimal`; list reads paginate with the
repository's cursor support (GSI1–4 conventions in the inventory above).
