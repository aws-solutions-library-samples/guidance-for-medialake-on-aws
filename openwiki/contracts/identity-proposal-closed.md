---
type: Event Contract
title: 'Event contract: IdentityProposalClosed'
description: Published when an identity proposal is decided, expired, purged or its subject erased; the Reviews service cancels the item if it is still open.
status: stable
generated:
  by: kiro/claude-opus-4.8
  at: '2026-11-25T00:00:00+00:00'
verified:
- by: process:validate-okf
  at: '2026-11-25T00:00:00+00:00'
sources:
- id: contracts-events-identity-proposal-closed-schema-json
  title: contracts/events/identity-proposal-closed.schema.json
  resource: ../../contracts/events/identity-proposal-closed.schema.json
id: identity-proposal-closed
owners:
- media-platform
provenance:
  extracted:
  - 'JSON Schema draft: https://json-schema.org/draft/2020-12/schema; schema id: https://example.com/contracts/events/identity-proposal-closed.schema.json.'
  - 'Enforced constants: detail-type=IdentityProposalClosed, source=media-lake.entities.'
  - 'Required detail fields (4): tenant_id, proposal_kind, proposal_id, outcome.'
  inferred: []
---

# Event contract: `identity-proposal-closed`

- **Schema:** `contracts/events/identity-proposal-closed.schema.json`
- **JSON Schema dialect:** `https://json-schema.org/draft/2020-12/schema`
- **Schema ID:** `https://example.com/contracts/events/identity-proposal-closed.schema.json`
- **detail-type const:** `IdentityProposalClosed`
- **source const:** `media-lake.entities`
- **Required envelope fields:** `detail-type`, `source`, `detail`
- **Required detail fields (4):** `tenant_id`, `proposal_kind`, `proposal_id`, `outcome`
- **Optional declared detail fields (1):** `decided_by`

The schema does not explicitly forbid unknown envelope fields. The detail schema does not explicitly forbid unknown detail fields.

## Registry entries

None. This means no entry was found in `contracts/consumers.json`; it does not prove the event has no runtime consumer.

## Related

* governed by [Service Communication and Event-Driven Architecture](../concepts/event-driven-architecture.md)
* the [Entities](../domains/entities/overview.md) concept

<!-- generated:examples:begin -->
## Examples

Schema-valid minimal EventBridge envelope synthesized from `contracts/events/identity-proposal-closed.schema.json`. Values honor `const`, `enum`, `type`, `format`, `pattern`, and required-field constraints; angle-bracket values are placeholders where the schema constrains only a string.

```json
{
  "detail-type": "IdentityProposalClosed",
  "source": "media-lake.entities",
  "detail": {
    "tenant_id": "t-0a1b2c3d",
    "proposal_kind": "voice.same_voice",
    "proposal_id": "proposal-123",
    "outcome": "<outcome>"
  }
}
```
<!-- generated:examples:end -->
