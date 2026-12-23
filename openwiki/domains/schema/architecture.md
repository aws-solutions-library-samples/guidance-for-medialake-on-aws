---
type: Domain Reference
title: Schema architecture
description: The components of the Schema service, what triggers each worker, the stores it uses,
  and code-derived structural facts.
status: draft
owners:
- media-platform
resource_refs:
- stack:SchemaServiceStack
- domain-layer:domain-schema
sources:
- id: schema-stack
  title: infra/stacks/schema_service_stack.py
  resource: ../../../infra/stacks/schema_service_stack.py
- id: schema-construct
  title: infra/constructs/domain/schema_service.py
  resource: ../../../infra/constructs/domain/schema_service.py
- id: schema-api-handler
  title: backend/src/schema/api/handler.py
  resource: ../../../backend/src/schema/api/handler.py
- id: schema-workers
  title: backend/src/schema/workers
  resource: ../../../backend/src/schema/workers
- id: hydration-stack
  title: infra/stacks/pipeline_hydration_stack.py
  resource: ../../../infra/stacks/pipeline_hydration_stack.py
provenance:
  extracted:
  - '32 HTTP route(s) parsed from @app.<verb>() decorators (verb+path).'
  - '7 event class(es) defined in domain/events.py; 0 class(es) confirmed emitted via a direct publish_event(Class(...)) call.'
  - 'Emission mechanisms detected: none detected via known patterns.'
  - 'DynamoDB table_name values declared in the service stack: DynamoConst.SCHEMA_TABLE, self._schema_table.table_name.'
  - '3 worker directory/directories with handler.py.'
  inferred:
  - The components, triggers and stores of the Schema service.
---

# Schema architecture

## Components

```mermaid
flowchart LR
    client[API clients and services] --> gw[API Gateway]
    gw --> api[Schema API function]
    api --> table[(schema table)]
    api --> outbox[(schema-outbox table)]
    api --> bus{{Event bus}}
    outbox --> sweep[Outbox sweep]
    sweep --> bus
    cr[Hydration stack custom resource] --> seeder[Catalog seeder]
    seeder --> table
    seeder --> outbox
    table -- stream --> relay[Name-history relay]
    relay --> bus
```

The diagram shows the API function and the catalog seeder as the two writers of the schema table,
the outbox that carries their events to the bus, and the worker that reads the table stream.

`SchemaServiceStack` deploys the service. It creates the schema table and the `SchemaService`
construct, which creates the API function, the outbox and its sweep, the name-history relay and the seeder function. The API function serves every route
under `/schemas`. It runs outside any VPC on its own role, and reads and writes only the schema
table, the outbox table and the app bus. The domain layer `domain-schema` carries `domain/` and `infra/`, and each
function packages its own entry directory.

## Workers

| Worker | Trigger | Purpose |
|---|---|---|
| `seed_catalog` | Custom resource `CatalogSeederCR` of the pipeline hydration stack | Write the platform catalog to the `SYSTEM` partition and announce each seeded major. |
| `outbox_sweep` | Schedule, every minute | Publish outbox rows older than one minute. |
| `name_history_relay` | The schema table stream | Announce name revisions and tombstones as `ResourceRenamed` and `ResourceDeleted`. |

The seeder is created in the schema stack, because that stack owns the table, the domain layer
and the IAM fence. A custom resource in the hydration stack invokes it, so that it runs at the end
of a deployment, after the services that consume its events exist.

## Stores

See [data model](data-model.md#stores).

## Related

- [Overview](overview.md)
- [Events](events.md)
- [API](api.md)

---

Every section from here to the end of the page is derived from the code by
`tools/knowledge/refresh_structural_facts.py` and is not edited by hand.

## Structural facts

<!-- generated:facts:begin -->
## HTTP API (32 routes, verified from decorators)

- **GET** (16): `/schemas/blocks`, `/schemas/blocks/<block_id>`, `/schemas/blocks/<block_id>/config`, `/schemas/blocks/<block_id>/draft`, `/schemas/blocks/<block_id>/impact`, `/schemas/blocks/<block_id>/index-state`, `/schemas/blocks/<block_id>/name-history`, `/schemas/blocks/<block_id>/versions`, `/schemas/blocks/<block_id>/versions/<version>`, `/schemas/blocks/<block_id>/versions/<version>/artifact`, `/schemas/blocks/by-namespace/<namespace>`, `/schemas/blocks/by-namespace/<namespace>/config`, `/schemas/capabilities`, `/schemas/fields`, `/schemas/fields/<field_id>`, `/schemas/mappings`
- **POST** (9): `/schemas/blocks`, `/schemas/blocks/<block_id>/copy`, `/schemas/blocks/<block_id>/draft`, `/schemas/blocks/<block_id>/draft/preview`, `/schemas/blocks/<block_id>/draft/publish`, `/schemas/blocks/<block_id>/versions/<major>/archive`, `/schemas/blocks/<block_id>/versions/<major>/deprecate`, `/schemas/fields`, `/schemas/reframe-crop-lanes`
- **PUT** (1): `/schemas/blocks/<block_id>/draft`
- **PATCH** (3): `/schemas/blocks/<block_id>`, `/schemas/blocks/<block_id>/config`, `/schemas/fields/<field_id>`
- **DELETE** (3): `/schemas/blocks/<block_id>`, `/schemas/blocks/<block_id>/draft`, `/schemas/fields/<field_id>`

## Events

Defined in `domain/events.py` (7): `BlockVersionPublished`, `BlockDeprecated`, `BlockArchived`, `BlockVersionDeprecated`, `BlockVersionArchived`, `BlockPresentationUpdated`, `BlockSettingsUpdated`.

No direct `publish_event(Class(...))` call was found.

## Worker directories with handler.py (3)

`name_history_relay`, `outbox_sweep`, `seed_catalog`

Trigger type (queue/stream/schedule/rule) is not inferred from the name; check the CDK event source.

## Python domain modules (31)

`applies_to`, `block_compiler`, `bump_classifier`, `capabilities`, `capability`, `catalog`, `content_mappings`, `errors`, `events`, `field_budget`, `field_summary`, `field_types`, `granularity_policy`, `hashing`, `identifiers`, `indexing`, `lifecycle`, `live_version`, `mapping_generator`, `member_tightenings`, `namespace`, `origin`, `origin_fence`, `path_resolver`, `presentation`, `records`, `reframe_crop`, `relationship`, `semver`, `source_tag`, `vocabulary`

## DynamoDB tables (declared in service stack)

`DynamoConst.SCHEMA_TABLE`, `self._schema_table.table_name`

## shared_utilities imports (AST)

`(root)`, `api_helpers`, `block_versions`, `content_mapping`, `dynamo_utils`, `event_constants`, `events`, `exceptions`, `health_route`, `id_utils`, `media_types`, `models`, `name_history_relay`, `outbox`, `purposes`, `request_context`, `time_utils`
<!-- generated:facts:end -->
