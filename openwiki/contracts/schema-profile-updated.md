---
type: Event Contract
title: 'Event contract: SchemaProfileUpdated'
description: A schema profile was edited.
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
- id: contracts-events-schema-profile-updated-schema-json
  title: contracts/events/schema-profile-updated.schema.json
  resource: ../../contracts/events/schema-profile-updated.schema.json
id: schema-profile-updated
owners:
- media-platform
provenance:
  extracted:
  - 'JSON Schema draft: https://json-schema.org/draft/2020-12/schema; schema id: https://example.com/contracts/events/schema-profile-updated.schema.json.'
  - 'Enforced constants: detail-type=SchemaProfileUpdated, source=media-lake.schema.'
  - 'Required detail fields (3): tenant_id, profile_id, revision.'
  inferred: []
---

# Event contract: `schema-profile-updated`

- **Schema:** `contracts/events/schema-profile-updated.schema.json`
- **JSON Schema dialect:** `https://json-schema.org/draft/2020-12/schema`
- **Schema ID:** `https://example.com/contracts/events/schema-profile-updated.schema.json`
- **detail-type const:** `SchemaProfileUpdated`
- **source const:** `media-lake.schema`
- **Required envelope fields:** `detail-type`, `source`, `detail`
- **Required detail fields (3):** `tenant_id`, `profile_id`, `revision`
- **Optional declared detail fields (6):** `at`, `performed_by`, `correlation_id`, `event_id`, `mount_table_digest`, `change`

The schema does not explicitly forbid unknown envelope fields. The detail schema does not explicitly forbid unknown detail fields.

## Registry entries

None. This means no entry was found in `contracts/consumers.json`; it does not prove the event has no runtime consumer.

## Related

* governed by [Service Communication and Event-Driven Architecture](../concepts/event-driven-architecture.md)

<!-- generated:examples:begin -->
## Examples

Schema-valid minimal EventBridge envelope synthesized from `contracts/events/schema-profile-updated.schema.json`. Values honor `const`, `enum`, `type`, `format`, `pattern`, and required-field constraints; angle-bracket values are placeholders where the schema constrains only a string.

```json
{
  "detail-type": "SchemaProfileUpdated",
  "source": "media-lake.schema",
  "detail": {
    "tenant_id": "t-0a1b2c3d",
    "profile_id": "profile-123",
    "revision": 1
  }
}
```
<!-- generated:examples:end -->
