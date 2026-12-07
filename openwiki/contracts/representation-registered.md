---
type: Event Contract
title: 'Event contract: RepresentationRegistered'
description: Emitted by the Asset Service when a representation is registered — the first source_original
  at ingest, or any later derived variant (proxy/mezzanine/thumbnail) via POST /v1/assets/{id}/representations.
status: stable
generated:
  by: agent/kiro
  at: '2026-09-07T20:01:32+00:00'
verified:
- by: process:validate-okf
  at: '2026-09-02T00:00:00+00:00'
- by: process:okf-quality-audit
  at: '2026-09-06T21:36:00+00:00'
- by: process:okf-quality-audit
  at: '2026-09-07T20:01:32+00:00'
sources:
- id: contracts-events-representation-registered-schema-json
  title: contracts/events/representation-registered.schema.json
  resource: ../../contracts/events/representation-registered.schema.json
id: representation-registered
owners:
- media-platform
relationships:
- type: relates_to
  target: contracts/consumers.json
  evidence: extracted
  note: 'Registry entries: node-middleware-python, node-middleware-js, entities-projector'
provenance:
  extracted:
  - 'JSON Schema draft: https://json-schema.org/draft/2020-12/schema; schema id: https://example.com/contracts/events/representation-registered.schema.json.'
  - 'Enforced constants: detail-type=RepresentationRegistered, source=media-lake.assets.'
  - 'Required detail fields (8): tenant_id, asset_id, representation_id, purposes, structure, version,
    produced_by, created_at.'
  - 'Registry entries in contracts/consumers.json: node-middleware-python, node-middleware-js, entities-projector.'
  inferred: []
---

# Event contract: `representation-registered`

- **Schema:** `contracts/events/representation-registered.schema.json`
- **JSON Schema dialect:** `https://json-schema.org/draft/2020-12/schema`
- **Schema ID:** `https://example.com/contracts/events/representation-registered.schema.json`
- **detail-type const:** `RepresentationRegistered`
- **source const:** `media-lake.assets`
- **Required envelope fields:** `detail-type`, `source`, `detail`
- **Required detail fields (8):** `tenant_id`, `asset_id`, `representation_id`, `purposes`, `structure`, `version_id`, `produced_by`, `created_at`
- **Optional declared detail fields (6):** `derived_from`, `provenance`, `suppress_triggers`, `size_bytes`, `components`, `correlation_id`

The schema does not explicitly forbid unknown envelope fields. The detail schema does not explicitly forbid unknown detail fields.

## Registry entries

`node-middleware-python`, `node-middleware-js`, `entities-projector`

These are declarations in `contracts/consumers.json`; this document does not infer runtime deployment from the registry alone.

## Related

* produced by [Asset Service](../domains/assets/overview.md)
* governed by [Service Communication and Event-Driven Architecture](../concepts/event-driven-architecture.md)
* consumed by [Node Middleware](../concepts/node-middleware.md) (registered in contracts/consumers.json)

<!-- generated:examples:begin -->
## Examples

Schema-valid minimal EventBridge envelope synthesized from `contracts/events/representation-registered.schema.json`. Values honor `const`, `enum`, `type`, `format`, `pattern`, and required-field constraints; angle-bracket values are placeholders where the schema constrains only a string.

```json
{
  "detail-type": "RepresentationRegistered",
  "source": "media-lake.assets",
  "detail": {
    "tenant_id": "t-0a1b2c3d",
    "asset_id": "asset-01HZX4Y2K3",
    "representation_id": "representation-123",
    "purposes": [
      "<purposes>"
    ],
    "structure": "<structure>",
    "version_id": "version-123",
    "produced_by": {
      "kind": "node_run",
      "nodeRunId": "<nodeRunId>"
    },
    "created_at": "2026-09-06T12:00:00Z"
  }
}
```
<!-- generated:examples:end -->
