---
type: Event Contract
title: "Event contract: AssetSourceRenditionsChanged"
description: "Emitted by the Asset Service when a watched source's renditions snapshot changed (PUT /assets/{id}/source-renditions, backend/src/assets/api/routes/manage_source_renditions.py), or when a derived asset's own store Source was attached as..."
status: stable
sources:
- id: contracts-events-asset-source-renditions-changed-schema-json
  title: contracts/events/asset-source-renditions-changed.schema.json
  resource: ../../contracts/events/asset-source-renditions-changed.schema.json
id: asset-source-renditions-changed
owners:
- media-platform
provenance:
  extracted:
  - "JSON Schema draft: https://json-schema.org/draft/2020-12/schema; schema id: https://example.com/contracts/events/asset-source-renditions-changed.schema.json."
  - "Enforced constants: detail-type=AssetSourceRenditionsChanged, source=media-lake.assets."
  - "Required detail fields (7): asset_id, tenant_id, connector_id, source_ref, timestamp, revision, observed_at."
  inferred: []
---

# Event contract: `asset-source-renditions-changed`

- **Schema:** `contracts/events/asset-source-renditions-changed.schema.json`
- **JSON Schema dialect:** `https://json-schema.org/draft/2020-12/schema`
- **Schema ID:** `https://example.com/contracts/events/asset-source-renditions-changed.schema.json`
- **detail-type const:** `AssetSourceRenditionsChanged`
- **source const:** `media-lake.assets`
- **Required envelope fields:** `detail-type`, `source`, `detail`
- **Required detail fields (7):** `asset_id`, `tenant_id`, `connector_id`, `source_ref`, `timestamp`, `revision`, `observed_at`
- **Optional declared detail fields (12):** `provider`, `representation_count`, `added`, `updated`, `removed`, `restored`, `purged`, `playing_external_id`, `previous_playing_external_id`, `identity_representation_id`, `retired_representation_id`, `suppress_triggers`

The schema does not explicitly forbid unknown envelope fields. The detail schema does not explicitly forbid unknown detail fields.

## Meaning

Emitted by the Asset Service when a watched source's renditions snapshot changed (PUT /assets/{id}/source-renditions, backend/src/assets/api/routes/manage_source_renditions.py), or when a derived asset's own store Source was attached as its one rendition (the derived-source attach publishes only this event, so no representation trigger starts a pipeline). Never emitted for a snapshot that changed nothing. added, updated, removed, restored and purged name representation ids (at most 32 each); no provider facts ride on the event. provider is the empty string for an attach, and observed_at is then the attach time. revision and representation_count are the values after the write. retired_representation_id names the intake representation the first snapshot retired, else null. Delivery is at-least-once. Open-content: unknown fields must be ignored, never rejected.

## Registry entries

None. This means no entry was found in `contracts/consumers.json`; it does not prove the event has no runtime consumer.

## Related

* produced by [Assets](../domains/assets/index.md)
* governed by [Service Communication and Event-Driven Architecture](../concepts/event-driven-architecture.md)

<!-- generated:examples:begin -->
## Examples

Schema-valid minimal EventBridge envelope synthesized from `contracts/events/asset-source-renditions-changed.schema.json`. Values honor `const`, `enum`, `type`, `format`, `pattern`, and required-field constraints; angle-bracket values are placeholders where the schema constrains only a string.

```json
{
  "detail-type": "AssetSourceRenditionsChanged",
  "source": "media-lake.assets",
  "detail": {
    "asset_id": "asset-01HZX4Y2K3",
    "tenant_id": "t-0a1b2c3d",
    "connector_id": "connector-123",
    "source_ref": "<source_ref>",
    "timestamp": "2026-09-06T12:00:00Z",
    "revision": 1,
    "observed_at": "2026-09-06T12:00:00Z"
  }
}
```
<!-- generated:examples:end -->
