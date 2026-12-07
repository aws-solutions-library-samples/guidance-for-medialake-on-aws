# Entity View Definition contract

The View Definition JSON Schema (`view-definition.schema.json`, draft 2020-12)
— the one cross-codebase shape for the documents the entity-page runtime
renders.

## Owner

The **entities domain** (`backend/src/entities/`). Structural validation runs
server-side on **every** `/v1/entity-views` write.

## Consumers

| Consumer | Path | Uses it for |
|---|---|---|
| `views_api` structural validator | `backend/src/entities/domain/view_definitions.py` | rejects every non-conforming write with field-level `ENTITYVIEW-001` errors |
| Frontend runtime renderer + component registry | `frontend/src/features/entities/` | the component catalog enum is the registry's key set (`view-renderer/__tests__/registry.conformance.test.ts` keeps the two in step) |
| Revalidation worker | `backend/src/entities/workers/revalidate_views/` | re-validates stored published bodies on schema drift |

## Rules (differ from `contracts/events/`)

This is a **write-validation contract**, not an event contract, so the
open-content rule of the events library does NOT apply here:

1. The shape is **closed** (`additionalProperties: false`) — a definition can
   never carry configuration the runtime ignores, and no field can
   carry a raw style value (style is presets-only by construction).
2. Reserved-not-evaluated fields (`visibilityRules`, action `confirmation` /
   `parameterFormRef`, the `relationship-contextual` placement) exist in the
   schema and are never authorable in v1.
3. `schemaVersion` is stamped on every definition (`const "1"` —
   greenfield: breaking changes allowed pre-launch, no migration machinery).
4. Wizard answers are **not** part of the definition — they live on the
   separate `VIEW#{entityTypeId}#WIZARD` row.

## Sync

The backend bundles a byte-identical copy at
`backend/src/entities/domain/view_definition_schema.json` (the domain layer
cannot read `contracts/` at Lambda runtime). The parity test
`backend/tests/entities/domain/test_view_definitions.py::test_bundled_schema_matches_contract`
fails on drift — edit the contract here first, then copy it over.
