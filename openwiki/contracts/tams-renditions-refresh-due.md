---
type: Event Contract
title: "Event contract: TamsRenditionsRefreshDue"
description: "The tick found the watched source's renditions snapshot older than renditionRefreshMinutes."
status: stable
sources:
- id: contracts-events-tams-renditions-refresh-due-schema-json
  title: contracts/events/tams-renditions-refresh-due.schema.json
  resource: ../../contracts/events/tams-renditions-refresh-due.schema.json
- id: contracts-events-tams-event-envelope-schema-json
  title: contracts/events/tams-event-envelope.schema.json
  resource: ../../contracts/events/tams-event-envelope.schema.json
id: tams-renditions-refresh-due
owners:
- media-platform
provenance:
  extracted:
  - "JSON Schema draft: https://json-schema.org/draft/2020-12/schema; schema id: https://example.com/contracts/events/tams-renditions-refresh-due.schema.json."
  - "Enforced constants: detail-type=TamsRenditionsRefreshDue, source=media-lake.connectors."
  - "Required detail fields (14): tenant_id, connector_id, connector_type, provider, tams_event_type, asset_id, source_ref, store, mode, observed_by, observed_at, delivery_id, event_group_id, deduplication_id."
  inferred: []
---

# Event contract: `tams-renditions-refresh-due`

- **Schema:** `contracts/events/tams-renditions-refresh-due.schema.json`
- **JSON Schema dialect:** `https://json-schema.org/draft/2020-12/schema`
- **Schema ID:** `https://example.com/contracts/events/tams-renditions-refresh-due.schema.json`
- **detail-type const:** `TamsRenditionsRefreshDue`
- **source const:** `media-lake.connectors`
- **Required envelope fields:** `detail-type`, `source`, `detail`
- **Required detail fields (0):** none
- **Optional declared detail fields (0):** none
- **Shared envelope:** `contracts/events/tams-event-envelope.schema.json` (`$defs/envelope`)

The schema does not explicitly forbid unknown envelope fields. The detail schema does not explicitly forbid unknown detail fields.

## Meaning

The tick found the watched source's renditions snapshot older than renditionRefreshMinutes. A pipeline refreshes the snapshot on it. Shares the envelope of tams-event-envelope.schema.json (asset_id, event_group_id and deduplication_id required). Delivery is at-least-once; consumers are idempotent. Open-content: unknown fields must be ignored, never rejected.

## Registry entries

None. This means no entry was found in `contracts/consumers.json`; it does not prove the event has no runtime consumer.

## Related

* governed by [Service Communication and Event-Driven Architecture](../concepts/event-driven-architecture.md)

<!-- generated:examples:begin -->
## Examples

Schema-valid minimal EventBridge envelope synthesized from `contracts/events/tams-renditions-refresh-due.schema.json`. Values honor `const`, `enum`, `type`, `format`, `pattern`, and required-field constraints; angle-bracket values are placeholders where the schema constrains only a string.

```json
{
  "detail-type": "TamsRenditionsRefreshDue",
  "source": "media-lake.connectors",
  "detail": {
    "tenant_id": "t-0a1b2c3d",
    "connector_id": "connector-123",
    "connector_type": "tams",
    "provider": "tams",
    "tams_event_type": null,
    "asset_id": "asset-01HZX4Y2K3",
    "source_ref": "33333333-3333-4333-8333-333333333333",
    "store": "store.example.test",
    "mode": "webhook",
    "observed_by": "delivery",
    "observed_at": "2026-09-06T12:00:00Z",
    "delivery_id": "delivery-123",
    "event_group_id": "f1c931fc-ba7d-43be-8202-22343df5ff26:33333333-3333-4333-8333-333333333333",
    "deduplication_id": "deduplication-123"
  }
}
```
<!-- generated:examples:end -->
