---
type: Event Contract
title: "Event contract: TamsDerivedSourceCreated"
description: "Emitted by the derived-source-write pipeline node (source media-lake.pipelines) when it first creates a derived asset's own store Source in the TAMS store: a metadata-only Source whose flows' segments reference the origin's existing..."
status: stable
sources:
- id: contracts-events-tams-derived-source-created-schema-json
  title: contracts/events/tams-derived-source-created.schema.json
  resource: ../../contracts/events/tams-derived-source-created.schema.json
id: tams-derived-source-created
owners:
- media-platform
provenance:
  extracted:
  - "JSON Schema draft: https://json-schema.org/draft/2020-12/schema; schema id: https://example.com/contracts/events/tams-derived-source-created.schema.json."
  - "Enforced constants: detail-type=TamsDerivedSourceCreated, source=media-lake.pipelines."
  - "Required detail fields (5): tenant_id, connector_id, asset_id, source_asset_id, derived_source_id."
  inferred: []
---

# Event contract: `tams-derived-source-created`

- **Schema:** `contracts/events/tams-derived-source-created.schema.json`
- **JSON Schema dialect:** `https://json-schema.org/draft/2020-12/schema`
- **Schema ID:** `https://example.com/contracts/events/tams-derived-source-created.schema.json`
- **detail-type const:** `TamsDerivedSourceCreated`
- **source const:** `media-lake.pipelines`
- **Required envelope fields:** `detail-type`, `source`, `detail`
- **Required detail fields (5):** `tenant_id`, `connector_id`, `asset_id`, `source_asset_id`, `derived_source_id`
- **Optional declared detail fields (5):** `event_id`, `timestamp`, `flow_ids`, `origin_external_id`, `store`

The schema does not explicitly forbid unknown envelope fields. The detail schema does not explicitly forbid unknown detail fields.

## Meaning

Emitted by the derived-source-write pipeline node (source media-lake.pipelines) when it first creates a derived asset's own store Source in the TAMS store: a metadata-only Source whose flows' segments reference the origin's existing media objects (no bytes copied). Informational: audit records it. It needs no order and carries no ordering or deduplication key. Delivery is at-least-once. Open-content: unknown fields must be ignored, never rejected.

## Registry entries

None. This means no entry was found in `contracts/consumers.json`; it does not prove the event has no runtime consumer.

## Related

* governed by [Service Communication and Event-Driven Architecture](../concepts/event-driven-architecture.md)

<!-- generated:examples:begin -->
## Examples

Schema-valid minimal EventBridge envelope synthesized from `contracts/events/tams-derived-source-created.schema.json`. Values honor `const`, `enum`, `type`, `format`, `pattern`, and required-field constraints; angle-bracket values are placeholders where the schema constrains only a string.

```json
{
  "detail-type": "TamsDerivedSourceCreated",
  "source": "media-lake.pipelines",
  "detail": {
    "tenant_id": "t-0a1b2c3d",
    "connector_id": "connector-123",
    "asset_id": "asset-01HZX4Y2K3",
    "source_asset_id": "source_asset-123",
    "derived_source_id": "33333333-3333-4333-8333-333333333333"
  }
}
```
<!-- generated:examples:end -->
