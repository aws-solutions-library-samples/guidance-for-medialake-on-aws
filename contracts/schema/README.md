# Schema Service V2 — contract fixture corpus

The normative contract is **`docs/api/schema.yaml`** (OpenAPI 3.1). This directory
holds the fixture corpus that makes it enforceable.

## Why a corpus rather than examples in the spec

Every consumer surface must work against the contract, and nothing is kept
backwards compatible — no shape version, no dual-read, no deprecation window.
There is therefore no shim in which a provider/consumer mismatch can hide, and an
end-to-end rebuild is far too late to discover which side guessed differently.

These fixtures are the shared target:

- the **provider** asserts its responses match them;
- each **consumer** asserts it can parse them;
- a drift then names the side that drifted, instead of surfacing as a failed
  worked example with no attribution.

## Layout and the naming convention

```
fixtures/<ComponentSchemaName>.<case>.valid.json     # MUST validate
fixtures/<ComponentSchemaName>.<case>.invalid.json   # MUST NOT validate
```

`<ComponentSchemaName>` must exist under `components/schemas` in the spec. The
suffix is what tells the suite which assertion to make, so a misnamed fixture
fails loudly rather than becoming silently unenforced.

Adding a fixture requires **no test change**. Validation lives in
`backend/tests/schema/test_api_contract_fixtures.py`, which runs inside the gated
`schema` backend domain.

## The invalid half is the point

A corpus of only happy paths can detect a contract that has been **broken**, but
not one that has been **loosened**. Several negative fixtures encode a rule that
was a live defect during the design review and would otherwise be reintroduced
without anyone noticing:

| Fixture | Guards |
| ------- | ------ |
| `CreateBlockVersionRequest.field-ref-with-major.invalid` | A field reference carrying `@major`, which names an entity that does not exist — there is no `FieldVersion` record. Caught a real hole: `BlockFieldReference` was open, so the extra key validated. |
| `UpdateBlockRequest.rename-namespace.invalid` | Renaming a Block `namespace`, which is the wire identifier the `_block` stamp, the grant vocabulary, storage keys and mapping paths are all built from. |
| `CacheKeyInputs.profile-ids-only.invalid` | A compilation cache key without the mount-table digest — i.e. the key that could not see a profile edit. |
| `UpdateFieldPresentationRequest.semantic-attribute.invalid` | A semantic attribute on the field update path, when a referenced field is immutable. |
| `Problem.bad-code-format.invalid` | An error code that is not `SCHEMA-NNN`. |

## Three rules the schema cannot express

These fixtures are stored as **legal shapes** on purpose, because no JSON Schema
can catch them. They exist so the provider suite has a concrete input and a
concrete expected `Problem` body to assert against:

| Fixture | Server rule |
| ------- | ----------- |
| `CreateFieldRequest.readable-slug-id-shape-is-legal.valid` | A supplied `fieldId` must be an **opaque UUID body**, not a readable slug → `SCHEMA-040`. |
| `CreateMountRequest.representation-purposes.valid` | `purposes` is accepted only on a **representation**-scope block; on any other scope it is `422` (`Mount.validate_against_block`). A block whose scope the profile cannot mount is `409` `SCHEMA-070`. |
| `UpdateMountRequest.capability-tightening-shape.valid` | A mount may not tighten a **capability flag**; `tightenings` is free-form, so this is enforced server-side. |
| `Problem.class-9-collision.valid` | One block mounted twice on one plane with overlapping `purposes` (empty overlaps everything) → `SCHEMA-056`. Needs the rest of the mount table, so it is a composition-time check. |

## Requests are closed; responses are open

Every request body sets `additionalProperties: false`, so a typo'd or obsolete
field is a **400** rather than a silent no-op — with no compatibility shim, a
silently-ignored field is how a caller comes to believe it set something it did
not. Response bodies stay **open**, because consumers must tolerate growth: the
capability key set expands when schemas change, and an added response
field must not break an older reader.

`Problem.details` is deliberately **two-shaped** (object *or* array) because both
shipped helpers are current — `api_helpers.error_response(...)` emits an array of
`{field, message}` while `register_exception_handlers()` emits the raiser's
object. Clients branch on the type. `Problem.details-as-array.valid` pins that.

## Change control

`contracts/schema/**` is registered in `contracts/consumers.json` under
`watch`, so a change here runs every registered consumer's conformance suite via
`make test-contracts`.
