---
type: Event Contract
title: 'Event contract: AssetStorageClassChanged'
description: 'The S3 connector Worker saw an object''s storage class change: a lifecycle rule transitioned it (transitionSource lifecycle) or Intelligent-Tiering moved its access tier (transitionSource intelligent_tiering).'
status: stable
generated:
  by: agent/kiro
  at: '2026-11-26T00:00:00+00:00'
sources:
- id: contracts-events-asset-storage-class-changed-schema-json
  title: contracts/events/asset-storage-class-changed.schema.json
  resource: ../../contracts/events/asset-storage-class-changed.schema.json
id: asset-storage-class-changed
owners:
- media-platform
provenance:
  extracted:
  - 'JSON Schema draft: https://json-schema.org/draft/2020-12/schema; schema id: https://example.com/contracts/events/asset-storage-class-changed.schema.json.'
  - 'Enforced constants: detail-type=AssetStorageClassChanged, source=media-lake.connectors.'
  - 'Required detail fields (4): connectorId, tenantId, storageLocation, transitionSource.'
  inferred: []
---

# Event contract: `asset-storage-class-changed`

- **Schema:** `contracts/events/asset-storage-class-changed.schema.json`
- **JSON Schema dialect:** `https://json-schema.org/draft/2020-12/schema`
- **Schema ID:** `https://example.com/contracts/events/asset-storage-class-changed.schema.json`
- **detail-type const:** `AssetStorageClassChanged`
- **source const:** `media-lake.connectors`
- **Required envelope fields:** `detail-type`, `source`, `detail`
- **Required detail fields (4):** `connectorId`, `tenantId`, `storageLocation`, `transitionSource`
- **Optional declared detail fields (2):** `eventTime`, `version`

The schema does not explicitly forbid unknown envelope fields. The detail schema does not explicitly forbid unknown detail fields.

The S3 connector Worker saw an object's storage class change: a lifecycle rule transitioned it (transitionSource lifecycle) or Intelligent-Tiering moved its access tier (transitionSource intelligent_tiering). The Worker has already PATCHed the Location's class (and access tier); the catalog-side result is EffectiveStorageClassChanged. camelCase: this is the connector event family's existing spelling.

## Registry entries

- `assets-storage-tiering-producer` (`contracts/consumers.json`): the assets domain publishes or consumes this event; conformance `backend/tests/assets/domain/test_tiering_events_contract.py`.

## Related

* governed by [Service Communication and Event-Driven Architecture](../concepts/event-driven-architecture.md)
* part of [Assets Domain](../domains/assets/overview.md), [storage tiering](../domains/assets/storage.md)
* spec: Asset storage tiering

<!-- generated:examples:begin -->
## Examples

Schema-valid minimal EventBridge envelope synthesized from `contracts/events/asset-storage-class-changed.schema.json`. Values honor `const`, `enum`, `type`, `format`, `pattern`, and required-field constraints; angle-bracket values are placeholders where the schema constrains only a string.

```json
{
  "detail-type": "AssetStorageClassChanged",
  "source": "media-lake.connectors",
  "detail": {
    "connectorId": "<connectorId>",
    "tenantId": "<tenantId>",
    "storageLocation": {
      "rootId": "<rootId>",
      "key": "<key>",
      "provider": "s3",
      "uri": "<uri>"
    },
    "transitionSource": "lifecycle"
  }
}
```
<!-- generated:examples:end -->
