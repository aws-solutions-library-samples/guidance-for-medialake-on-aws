---
type: Event Contract
title: 'Event contract: AssetMetadataUpdated'
description: Emitted by the Asset Service (the scope owner — never the pipeline) when a new MetaVersion
  is written to an asset-scoped namespace.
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
- id: contracts-events-asset-metadata-updated-schema-json
  title: contracts/events/asset-metadata-updated.schema.json
  resource: ../../contracts/events/asset-metadata-updated.schema.json
id: asset-metadata-updated
owners:
- media-platform
relationships:
- type: relates_to
  target: contracts/consumers.json
  evidence: extracted
  note: 'Registry entries: node-middleware-python, node-middleware-js, entities-projector'
provenance:
  extracted:
  - 'JSON Schema draft: https://json-schema.org/draft/2020-12/schema; schema id: https://example.com/contracts/events/asset-metadata-updated.schema.json.'
  - 'Enforced constants: detail-type=AssetMetadataUpdated, source=media-lake.assets.'
  - 'Required detail fields (7): tenant_id, scope, grain, resource_id, namespace, compliance_status, at.'
  - 'Registry entries in contracts/consumers.json: node-middleware-python, node-middleware-js, entities-projector.'
  inferred: []
---

# Event contract: `asset-metadata-updated`

- **Schema:** `contracts/events/asset-metadata-updated.schema.json`
- **JSON Schema dialect:** `https://json-schema.org/draft/2020-12/schema`
- **Schema ID:** `https://example.com/contracts/events/asset-metadata-updated.schema.json`
- **detail-type const:** `AssetMetadataUpdated`
- **source const:** `media-lake.assets`
- **Required envelope fields:** `detail-type`, `source`, `detail`
- **Required detail fields (7):** `tenant_id`, `scope`, `grain`, `resource_id`, `namespace`, `compliance_status`, `at`
- **Optional declared detail fields (13):** `asset_id`, `segment_id`, `layer`, `meta_version`, `versioned`, `alias`, `ranges`, `confidence`, `created_by_run_id`, `created_by`, `execution_id`, `provenance`, `correlation_id`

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

Schema-valid minimal EventBridge envelope synthesized from `contracts/events/asset-metadata-updated.schema.json`. Values honor `const`, `enum`, `type`, `format`, `pattern`, and required-field constraints; angle-bracket values are placeholders where the schema constrains only a string.

```json
{
  "detail-type": "AssetMetadataUpdated",
  "source": "media-lake.assets",
  "detail": {
    "tenant_id": "t-0a1b2c3d",
    "scope": "asset",
    "grain": "whole",
    "resource_id": "resource-123",
    "namespace": "<namespace>",
    "compliance_status": "compliant",
    "at": "2026-09-06T12:00:00Z",
    "created_by_run_id": "created_by_run-123",
    "versioned": false
  }
}
```
<!-- generated:examples:end -->
