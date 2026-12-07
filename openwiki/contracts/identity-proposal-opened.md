---
type: Event Contract
title: 'Event contract: IdentityProposalOpened'
description: Published by the entities proposal outbox when an identity proposal is written; the Reviews service opens one identity.proposal item for it.
status: stable
generated:
  by: kiro/claude-opus-4.8
  at: '2026-11-25T00:00:00+00:00'
verified:
- by: process:validate-okf
  at: '2026-11-25T00:00:00+00:00'
sources:
- id: contracts-events-identity-proposal-opened-schema-json
  title: contracts/events/identity-proposal-opened.schema.json
  resource: ../../contracts/events/identity-proposal-opened.schema.json
id: identity-proposal-opened
owners:
- media-platform
provenance:
  extracted:
  - 'JSON Schema draft: https://json-schema.org/draft/2020-12/schema; schema id: https://example.com/contracts/events/identity-proposal-opened.schema.json.'
  - 'Enforced constants: detail-type=IdentityProposalOpened, source=media-lake.entities.'
  - 'Required detail fields (3): tenant_id, proposal_kind, proposal_id.'
  inferred: []
---

# Event contract: `identity-proposal-opened`

- **Schema:** `contracts/events/identity-proposal-opened.schema.json`
- **JSON Schema dialect:** `https://json-schema.org/draft/2020-12/schema`
- **Schema ID:** `https://example.com/contracts/events/identity-proposal-opened.schema.json`
- **detail-type const:** `IdentityProposalOpened`
- **source const:** `media-lake.entities`
- **Required envelope fields:** `detail-type`, `source`, `detail`
- **Required detail fields (3):** `tenant_id`, `proposal_kind`, `proposal_id`
- **Optional declared detail fields (6):** `subjects`, `score`, `evidence`, `context`, `created_at`, `team_id`

The schema does not explicitly forbid unknown envelope fields. The detail schema does not explicitly forbid unknown detail fields.

## Registry entries

None. This means no entry was found in `contracts/consumers.json`; it does not prove the event has no runtime consumer.

## Related

* governed by [Service Communication and Event-Driven Architecture](../concepts/event-driven-architecture.md)
* the [Entities](../domains/entities/overview.md) concept

<!-- generated:examples:begin -->
## Examples

Schema-valid minimal EventBridge envelope synthesized from `contracts/events/identity-proposal-opened.schema.json`. Values honor `const`, `enum`, `type`, `format`, `pattern`, and required-field constraints; angle-bracket values are placeholders where the schema constrains only a string.

```json
{
  "detail-type": "IdentityProposalOpened",
  "source": "media-lake.entities",
  "detail": {
    "tenant_id": "t-0a1b2c3d",
    "proposal_kind": "voice.same_voice",
    "proposal_id": "proposal-123"
  }
}
```
<!-- generated:examples:end -->
