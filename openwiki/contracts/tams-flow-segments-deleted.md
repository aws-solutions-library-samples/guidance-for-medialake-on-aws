---
type: Event Contract
title: "Event contract: TamsFlowSegmentsDeleted"
description: "Media left one of the watched source's playing flows (store retention or a delete)."
status: stable
sources:
- id: contracts-events-tams-flow-segments-deleted-schema-json
  title: contracts/events/tams-flow-segments-deleted.schema.json
  resource: ../../contracts/events/tams-flow-segments-deleted.schema.json
- id: contracts-events-tams-event-envelope-schema-json
  title: contracts/events/tams-event-envelope.schema.json
  resource: ../../contracts/events/tams-event-envelope.schema.json
id: tams-flow-segments-deleted
owners:
- media-platform
provenance:
  extracted:
  - "JSON Schema draft: https://json-schema.org/draft/2020-12/schema; schema id: https://example.com/contracts/events/tams-flow-segments-deleted.schema.json."
  - "Enforced constants: detail-type=TamsFlowSegmentsDeleted, source=media-lake.connectors."
  - "Required detail fields (17): tenant_id, connector_id, connector_type, provider, tams_event_type, asset_id, source_ref, store, mode, observed_by, observed_at, delivery_id, event_group_id, deduplication_id, flow_id, available_from, available_from_moved."
  inferred: []
---

# Event contract: `tams-flow-segments-deleted`

- **Schema:** `contracts/events/tams-flow-segments-deleted.schema.json`
- **JSON Schema dialect:** `https://json-schema.org/draft/2020-12/schema`
- **Schema ID:** `https://example.com/contracts/events/tams-flow-segments-deleted.schema.json`
- **detail-type const:** `TamsFlowSegmentsDeleted`
- **source const:** `media-lake.connectors`
- **Required envelope fields:** `detail-type`, `source`, `detail`
- **Required detail fields (3):** `flow_id`, `available_from`, `available_from_moved`
- **Optional declared detail fields (2):** `deleted_timerange`, `removed`
- **Shared envelope:** `contracts/events/tams-event-envelope.schema.json` (`$defs/envelope`)

The schema does not explicitly forbid unknown envelope fields. The detail schema does not explicitly forbid unknown detail fields.

## Meaning

Media left one of the watched source's playing flows (store retention or a delete). available_from is the newest available start the connector has seen over the playing flows, cumulative; available_from_moved says whether this event raised it, and removed names the span that left. deleted_timerange is absent after a poll or sweep. Shares the envelope of tams-event-envelope.schema.json (asset_id, event_group_id and deduplication_id required). Delivery is at-least-once; consumers are idempotent. Open-content: unknown fields must be ignored, never rejected.

## Registry entries

None. This means no entry was found in `contracts/consumers.json`; it does not prove the event has no runtime consumer.

## Related

* governed by [Service Communication and Event-Driven Architecture](../concepts/event-driven-architecture.md)

<!-- generated:examples:begin -->
## Examples

Schema-valid minimal EventBridge envelope synthesized from `contracts/events/tams-flow-segments-deleted.schema.json`. Values honor `const`, `enum`, `type`, `format`, `pattern`, and required-field constraints; angle-bracket values are placeholders where the schema constrains only a string.

```json
{
  "detail-type": "TamsFlowSegmentsDeleted",
  "source": "media-lake.connectors",
  "detail": {
    "flow_id": "33333333-3333-4333-8333-333333333333",
    "available_from": "1761400807000000000",
    "available_from_moved": true,
    "tenant_id": "t-0a1b2c3d",
    "connector_id": "connector-123",
    "connector_type": "tams",
    "provider": "tams",
    "tams_event_type": "flows/segments_deleted",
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
