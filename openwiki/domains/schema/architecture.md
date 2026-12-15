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
  - '39 HTTP route(s) parsed from @app.<verb>() decorators (verb+path).'
  - '7 event class(es) defined in domain/events.py; 0 class(es) confirmed emitted via a direct publish_event(Class(...)) call.'
  - 'Emission mechanisms detected: none detected via known patterns.'
  - 'DynamoDB table_name values declared in the service stack: DynamoConst.SCHEMA_TABLE, self._schema_table.table_name.'
  - '4 worker directory/directories with handler.py.'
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
    bus -- PathRemovalRequested --> queue[[schema-path-removal queue]]
    queue --> remover[Path-removal recorder]
    remover --> table
```

The diagram shows the API function and the catalog seeder as the two writers of the schema table,
the outbox that carries their events to the bus, and the two workers that read the table stream and
the bus.

`SchemaServiceStack` deploys the service. It creates the schema table and the `SchemaService`
construct, which creates the API function, the outbox and its sweep, the path-removal queue and
recorder, the name-history relay and the seeder function. The API function serves every route
under `/schemas`. It runs outside any VPC on its own role, and reads and writes only the schema
table, the outbox table and the app bus. The domain layer `domain-schema` carries `domain/` and `infra/`, and each
function packages its own entry directory.

## Workers

| Worker | Trigger | Purpose |
|---|---|---|
| `seed_catalog` | Custom resource `CatalogSeederCR` of the pipeline hydration stack | Write the platform catalog to the `SYSTEM` partition and announce each seeded major. |
| `path_removal` | The `schema-path-removal` queue, fed by a bus rule on `PathRemovalRequested`; batches of 10 with partial-batch failures | Record one `PATHREMOVAL#` row per mount removal. |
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
## HTTP API (39 routes, verified from decorators)

- **GET** (20): `/schemas/axes`, `/schemas/axes/<axis_id>`, `/schemas/blocks`, `/schemas/blocks/<block_id>`, `/schemas/blocks/<block_id>/config`, `/schemas/blocks/<block_id>/dependents`, `/schemas/blocks/<block_id>/name-history`, `/schemas/blocks/<block_id>/versions`, `/schemas/blocks/<block_id>/versions/<major>`, `/schemas/blocks/<block_id>/versions/<major>/artifact`, `/schemas/blocks/by-namespace/<namespace>`, `/schemas/blocks/by-namespace/<namespace>/config`, `/schemas/capabilities`, `/schemas/fields`, `/schemas/fields/<field_id>`, `/schemas/mappings`, `/schemas/profiles`, `/schemas/profiles/<profile_id>`, `/schemas/profiles/<profile_id>/mounts`, `/schemas/profiles/<profile_id>/mounts/<mount_id>`
- **POST** (13): `/schemas/axes`, `/schemas/blocks`, `/schemas/blocks/<block_id>/copy`, `/schemas/blocks/<block_id>/versions`, `/schemas/blocks/<block_id>/versions/<major>/archive`, `/schemas/blocks/<block_id>/versions/<major>/deprecate`, `/schemas/blocks/<block_id>/versions/<major>/publish`, `/schemas/compositions/resolve`, `/schemas/compositions/validate`, `/schemas/fields`, `/schemas/profiles`, `/schemas/profiles/<profile_id>/mounts`, `/schemas/reframe-crop-lanes`
- **PATCH** (5): `/schemas/blocks/<block_id>`, `/schemas/blocks/<block_id>/config`, `/schemas/fields/<field_id>`, `/schemas/profiles/<profile_id>`, `/schemas/profiles/<profile_id>/mounts/<mount_id>`
- **DELETE** (1): `/schemas/profiles/<profile_id>/mounts/<mount_id>`

## Events

Defined in `domain/events.py` (7): `BlockVersionPublished`, `BlockDeprecated`, `BlockArchived`, `BlockVersionDeprecated`, `BlockVersionArchived`, `BlockPresentationUpdated`, `PathRemovalRequested`.

No direct `publish_event(Class(...))` call was found.

## Consumed events (registry)

`contracts/consumers.json` registers this domain as consuming: `path-removal-requested`. Corroborate with the domain CDK rule before treating as live.

## Worker directories with handler.py (4)

`name_history_relay`, `outbox_sweep`, `path_removal`, `seed_catalog`

Trigger type (queue/stream/schedule/rule) is not inferred from the name; check the CDK event source.

## Python domain modules (32)

`block_compiler`, `capabilities`, `capability`, `catalog`, `co_occurrence`, `conflicts`, `content_mappings`, `dependents`, `errors`, `events`, `field_budget`, `field_summary`, `field_types`, `granularity_policy`, `hashing`, `identifiers`, `instance_validator`, `lifecycle`, `mapping_generator`, `member_tightenings`, `mount_table`, `namespace`, `origin`, `origin_fence`, `path_removal`, `path_resolver`, `presentation`, `records`, `reframe_crop`, `relationship`, `semver`, `vocabulary`

## DynamoDB tables (declared in service stack)

`DynamoConst.SCHEMA_TABLE`, `self._schema_table.table_name`

## shared_utilities imports (AST)

`(root)`, `api_helpers`, `content_mapping`, `dynamo_utils`, `event_constants`, `events`, `exceptions`, `health_route`, `id_utils`, `models`, `name_history_relay`, `outbox`, `purposes`, `request_context`, `time_utils`
<!-- generated:facts:end -->
