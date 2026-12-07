---
type: Event Contract
title: 'Event contract: EffectiveStorageClassChanged'
description: A per-Location storage change (class, status or delete marker) recomputed the representation's and the asset's effective_storage_class / effective_storage_status rollups.
status: stable
generated:
  by: agent/kiro
  at: '2026-11-26T00:00:00+00:00'
sources:
- id: contracts-events-effective-storage-class-changed-schema-json
  title: contracts/events/effective-storage-class-changed.schema.json
  resource: ../../contracts/events/effective-storage-class-changed.schema.json
id: effective-storage-class-changed
owners:
- media-platform
provenance:
  extracted:
  - 'JSON Schema draft: https://json-schema.org/draft/2020-12/schema; schema id: https://example.com/contracts/events/effective-storage-class-changed.schema.json.'
  - 'Enforced constants: detail-type=EffectiveStorageClassChanged, source=media-lake.assets.'
  - 'Required detail fields (5): tenant_id, asset_id, asset_effective_storage_class, asset_effective_storage_status, triggering_location_id.'
  inferred: []
---

# Event contract: `effective-storage-class-changed`

- **Schema:** `contracts/events/effective-storage-class-changed.schema.json`
- **JSON Schema dialect:** `https://json-schema.org/draft/2020-12/schema`
- **Schema ID:** `https://example.com/contracts/events/effective-storage-class-changed.schema.json`
- **detail-type const:** `EffectiveStorageClassChanged`
- **source const:** `media-lake.assets`
- **Required envelope fields:** `detail-type`, `source`, `detail`
- **Required detail fields (5):** `tenant_id`, `asset_id`, `asset_effective_storage_class`, `asset_effective_storage_status`, `triggering_location_id`
- **Optional declared detail fields (7):** `at`, `performed_by`, `correlation_id`, `event_id`, `representation_id`, `representation_effective_storage_class`, `suppress_triggers`

The schema does not explicitly forbid unknown envelope fields. The detail schema does not explicitly forbid unknown detail fields.

A per-Location storage change (class, status or delete marker) recomputed the representation's and the asset's effective_storage_class / effective_storage_status rollups. Emitted by PATCH /assets/{id}/locations/{locId} and the storage-tier sweep; the search indexer and the pipeline trigger workers consume it.

## Registry entries

- `assets-storage-tiering-producer` (`contracts/consumers.json`): the assets domain publishes or consumes this event; conformance `backend/tests/assets/domain/test_tiering_events_contract.py`.

## Related

* governed by [Service Communication and Event-Driven Architecture](../concepts/event-driven-architecture.md)
* part of [Assets Domain](../domains/assets/overview.md), [storage tiering](../domains/assets/storage.md)
* spec: Asset storage tiering

<!-- generated:examples:begin -->
## Examples

Schema-valid minimal EventBridge envelope synthesized from `contracts/events/effective-storage-class-changed.schema.json`. Values honor `const`, `enum`, `type`, `format`, `pattern`, and required-field constraints; angle-bracket values are placeholders where the schema constrains only a string.

```json
{
  "detail-type": "EffectiveStorageClassChanged",
  "source": "media-lake.assets",
  "detail": {
    "tenant_id": "t-0a1b2c3d",
    "asset_id": "asset-01HZX4Y2K3",
    "asset_effective_storage_class": "<asset_effective_storage_class>",
    "asset_effective_storage_status": "<asset_effective_storage_status>",
    "triggering_location_id": "triggering_location-123"
  }
}
```
<!-- generated:examples:end -->
