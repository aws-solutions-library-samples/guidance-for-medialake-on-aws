---
type: Platform Concept
title: Entity Graph Contract and Projections
description: Entity graph schema and projections for entities, relationships, provenance, and searchable
  graph views.
status: stable
generated: { by: "kiro", at: "2026-12-02T00:17:17.887Z" }
verified:
- by: process:validate-okf
  at: '2026-09-03T00:00:00+00:00'
- by: process:okf-quality-audit
  at: '2026-09-06T21:36:00+00:00'
- by: process:okf-quality-audit
  at: '2026-09-07T20:01:32+00:00'
sources:
- id: contracts-entity-graph-graph-schema-json
  title: contracts/entity-graph/graph.schema.json
  resource: ../../contracts/entity-graph/graph.schema.json
- id: backend-src-entities-domain-graph-schema-json
  title: backend/src/entities/domain/graph_schema.json
  resource: ../../backend/src/entities/domain/graph_schema.json
- id: backend-src-entities-domain-graph-contract-py
  title: backend/src/entities/domain/graph_contract.py
  resource: ../../backend/src/entities/domain/graph_contract.py
- id: backend-src-entities-workers-graph-sync
  title: backend/src/entities/workers/graph_sync
  resource: ../../backend/src/entities/workers/graph_sync
- id: backend-src-entities-workers-lineage-projector
  title: backend/src/entities/workers/lineage_projector
  resource: ../../backend/src/entities/workers/lineage_projector
- id: backend-src-entities-api-routes-get-entity-graph-py
  title: backend/src/entities/api/routes/get_entity_graph.py
  resource: ../../backend/src/entities/api/routes/get_entity_graph.py
id: concept-entity-graph
owners:
- media-platform
resource_refs:
- service:neptune
relationships:
- type: relates_to
  target: domain-entities
  evidence: extracted
- type: relates_to
  target: integration-lineage-events
  evidence: extracted
provenance:
  extracted:
  - Both graph.schema.json copies define EntityGraphNeighborhood with required focus, nodes, edges and
    truncation fields.
  - graph_sync and lineage_projector are separate entity workers with separate mappings/dispatch.
  - get_entity_graph.py exposes graph neighborhood reads through the Entities API.
  inferred: []
---

# Entity Graph Contract and Projections

## Read contract

The checked-in entity graph JSON schema requires four top-level fields:

- `focus`
- `nodes`
- `edges`
- `truncation`

The contract copy under `contracts/entity-graph/` and the domain copy currently share the same title
and top-level required fields. Tests should guard full equivalence if both remain authoritative.

## Writers

- `graph_sync` handles asset/entity/relationship synchronization into graph/search projections.
- `lineage_projector` handles node-run, metadata alias/version and representation lineage events.
- Other entity workers handle identity, rollups and read-plane projections.

Therefore no single worker is the universal graph projector.

## Reader

The Entities API exposes graph neighborhood routes via `get_entity_graph.py` and related traversal
routes. Runtime graph semantics must be checked against mapper/projector code and schema, not old
diagrams or vertex labels in legacy docs.

## Related

* relates to [Entities Domain](../domains/entities/overview.md)
<!-- openwiki: broken internal link [../integrations/integration-lineage-events.md] file "../integrations/integration-lineage-events.md" does not exist. Fix the href or restore the target, then delete this comment. -->
* relates to [Integration: Lineage and metadata projection](../integrations/integration-lineage-events.md)
