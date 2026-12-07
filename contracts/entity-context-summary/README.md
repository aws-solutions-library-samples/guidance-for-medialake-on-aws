# Entity Context Summary contract

The context-summary payload JSON Schema (`context-summary.schema.json`, draft
2020-12) — the one cross-codebase shape for the `data` body of
`GET /v1/entities/{id}/context-summary`, the single page-open aggregation read.

## Owner

The **entities domain** (`backend/src/entities/api/routes/context_summary.py`).
One OpenSearch aggregation (msearch over the entity read-plane projections)
plus the ancestry walk and the server-evaluated action set, assembled in one
response.

## Consumers

| Consumer | Path | Uses it for |
|---|---|---|
| Frontend page renderer | `frontend/src/features/entities/` | jump-bar chip counts, header actions, breadcrumb ancestry — rendered immediately at page open, no waterfalls |
| Section read routes | `backend/src/entities/api/routes/` | cross-check: a section's rows come from the SAME filtered query as its summary count, so the two can never disagree |

## Rules (differ from `contracts/events/`)

This is a **read-payload contract**, not an event contract, so the
open-content rule of the events library does NOT apply here:

1. The shape is **closed** (`additionalProperties: false`) — the renderer
   never receives fields it silently ignores. The ONE deliberate opening is
   `actions`: its **value shape** is pinned (`additionalProperties: {type:
   boolean}`) while its **key set** evolves with the platform's affordances.
   `actionSlots` is a closed shape like everything else.
2. Everything is **camelCase** on the wire (the route emits a plain camelCase
   payload via `convert_case=False` so the fallback echo's nulls stay
   explicit).
3. The payload is **per-principal**: counts are caller-permission-filtered
   and actions are evaluated for the caller — it must **never be
   shared-cached** (`Cache-Control: private`, no ETag). Permission filtering
   is at **tenant granularity** today (the caller's `entities:read` spans the
   tenant; no per-entity ACLs exist in the platform) — if per-entity ACLs
   ever land, the filter tightens here without a shape change.
4. **Actions are fail-closed**: only server-evaluated affordances appear;
   absent evaluation = omitted affordance. This holds in two layers, which
   answer different questions and are both required:

   - `actions.runWorkflow` — ONE tenant-wide boolean, `pipelines:execute` AND
     "the workflow projection knows of at least one live workflow". Fail-CLOSED on
     ignorance: a tenant the projection knows nothing about renders no workflow
     surface at all. Costs one `Limit=1` query whatever the definition binds.
   - `actionSlots` — the per-slot EFFECTIVE SET:
     platform authz ∩ the author's visibility rules ∩ workflow existence. A
     slot failing any term is **absent**, never present-and-disabled, and the
     reason is logged server-side rather than sent (a reason on the wire is a
     reason an attacker can enumerate). Present-and-**empty** is meaningful:
     "evaluated, nothing offered". A renderer must draw nothing at all for a
     placement with no entries — no empty toolbar, no disabled control.

   The two postures differ deliberately. The coarse gate fails closed on
   ignorance; the per-slot existence term refutes only on **evidence** (a
   `PipelineDeleted` tombstone), because the projection has no backfill and
   treating "never heard of it" as proof of deletion would hide every workflow
   created before the projection worker deployed. See
   `backend/src/entities/domain/action_slots.py` for the full argument.
5. **Tombstones count where rendered**: counts apply no tombstone
   filter because the section read routes render tombstoned endpoints/assets as
   tombstones.

## What `actionSlots` does NOT decide

It decides whether to **offer**. The pipelines domain decides whether to
**run**, and it is asked separately — the launch is a browser call to
`POST /v1/pipelines/{workflowId}/executions` carrying the reader's own JWT (see
`contracts/entity-workflow-launch/`), so that domain re-checks existence, the
per-pipeline `trigger` grant and DEPLOYED status against the real user.

The consequence worth stating: `pipelines:execute` is a **coarser** claim than
the per-pipeline `trigger` grant this contract cannot see (grants live in the
pipelines domain's permissions table, and one domain never reads another domain's tables). So a
reader holding `pipelines:execute` but no `trigger` grant on that specific
pipeline IS offered the action and is refused at launch. The refusal is
attributed and legible rather than silent; closing it soundly needs an internal
"which of these pipeline ids may this user trigger" route on the pipelines
domain, which does not exist and is filed.

## Primary-count derivation (normative)

Which summary field is THE primary count source per catalog component. A
renderer must not derive a component's primary count any other way; the
section-query-borne rows are exempt — their counts arrive
with the section's own query, and the component renders countless until that
arrival.

The dimension lists are bounded: `counts.relationships` and
`counts.assets.byType` each carry at most **100** buckets (the aggregation's
bound) — beyond that, rarer types are absent from the summary and their
sections rely on section-query-borne counts.

| Catalog component | Primary count source |
|---|---|
| relationship-list | `counts.relationships[relationshipType + direction].count` |
| asset-grid / asset-table | `counts.assets.byType[assetType].count` (or `counts.assets.total` when un-typed) |
| breadcrumb | `ancestry[relationshipType].chain` (the chain itself; its length is the depth) |
| saved-filter chips | **section-query-borne** (exempt — arrives with the section's own query; render countless until arrival) |
| timeline markers | **section-query-borne** (exempt — same rule) |
| header actions | `actions.*` (booleans; absent key = affordance not offered) |

## Sync

The backend bundles a byte-identical copy at
`backend/src/entities/domain/context_summary_schema.json` (Lambda cannot read
`contracts/` at runtime; the route suite validates live responses against the
bundled copy). The parity test
`backend/tests/entities/api/routes/test_context_summary.py::test_bundled_schema_matches_contract`
fails on drift — edit the contract here first, then copy it over.
