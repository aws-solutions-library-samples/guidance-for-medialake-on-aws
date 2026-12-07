---
type: Event Contract
title: 'Event contract: MetadataAliasUpdated'
description: 'Emitted by the scope owner (Asset / Entity — Collections deferred; never the pipeline) when
  a MetaVersion alias moves: a candidate is promoted to production, or production is rolled back.'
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
- id: contracts-events-metadata-alias-updated-schema-json
  title: contracts/events/metadata-alias-updated.schema.json
  resource: ../../contracts/events/metadata-alias-updated.schema.json
id: metadata-alias-updated
owners:
- media-platform
relationships:
- type: relates_to
  target: contracts/consumers.json
  evidence: extracted
  note: 'Registry entries: node-middleware-python, node-middleware-js, entities-projector'
provenance:
  extracted:
  - 'JSON Schema draft: https://json-schema.org/draft/2020-12/schema; schema id: https://example.com/contracts/events/metadata-alias-updated.schema.json.'
  - 'Enforced constants: detail-type=MetadataAliasUpdated, source=none.'
  - 'Required detail fields (10): tenant_id, scope, grain, resource_id, namespace, alias, from_version,
    to_version, actor, at.'
  - 'Registry entries in contracts/consumers.json: node-middleware-python, node-middleware-js, entities-projector.'
  inferred: []
---

# Event contract: `metadata-alias-updated`

- **Schema:** `contracts/events/metadata-alias-updated.schema.json`
- **JSON Schema dialect:** `https://json-schema.org/draft/2020-12/schema`
- **Schema ID:** `https://example.com/contracts/events/metadata-alias-updated.schema.json`
- **detail-type const:** `MetadataAliasUpdated`
- **source const:** `not constrained`
- **Required envelope fields:** `detail-type`, `source`, `detail`
- **Required detail fields (10):** `tenant_id`, `scope`, `grain`, `resource_id`, `namespace`, `alias`, `from_version`, `to_version`, `actor`, `at`
- **Optional declared detail fields (4):** `asset_id`, `action`, `reason`, `correlation_id`

The schema does not explicitly forbid unknown envelope fields. The detail schema does not explicitly forbid unknown detail fields.

## Registry entries

`node-middleware-python`, `node-middleware-js`, `entities-projector`

These are declarations in `contracts/consumers.json`; this document does not infer runtime deployment from the registry alone.

## Related

* governed by [Service Communication and Event-Driven Architecture](../concepts/event-driven-architecture.md)
* consumed by [Node Middleware](../concepts/node-middleware.md) (registered in contracts/consumers.json)

<!-- generated:examples:begin -->
## Examples

Schema-valid minimal EventBridge envelope synthesized from `contracts/events/metadata-alias-updated.schema.json`. Values honor `const`, `enum`, `type`, `format`, `pattern`, and required-field constraints; angle-bracket values are placeholders where the schema constrains only a string.

```json
{
  "detail-type": "MetadataAliasUpdated",
  "source": "media-lake.assets",
  "detail": {
    "tenant_id": "t-0a1b2c3d",
    "scope": "asset",
    "grain": "whole",
    "resource_id": "resource-123",
    "namespace": "<namespace>",
    "alias": "production",
    "from_version": 1,
    "to_version": 1,
    "actor": {
      "type": "human",
      "id": "<id>"
    },
    "at": "2026-09-06T12:00:00Z"
  }
}
```
<!-- generated:examples:end -->
