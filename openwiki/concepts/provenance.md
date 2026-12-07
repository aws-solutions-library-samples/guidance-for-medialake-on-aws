---
type: Platform Concept
id: concept-provenance
title: Provenance stamps (who and what produced a version)
description: One provenance stamp per artefact version, recorded by the owning service, with model and prompt attribution only for verified pipeline or agent runs.
status: stable
generated: { by: "kiro", at: "2026-10-09T00:44:48.883Z" }
verified:
- by: process:code-review
  at: '2026-10-06T20:45:00+00:00'
sources:
- id: shared-provenance
  title: shared_utilities/provenance.py
  resource: ../../layers/shared-utilities/python/shared_utilities/provenance.py
- id: provenance-defs
  title: contracts/events/provenance.defs.schema.json
  resource: ../../contracts/events/provenance.defs.schema.json
- id: provenance-contract-readme
  title: contracts/provenance/README.md
  resource: ../../contracts/provenance/README.md
- id: node-run-verification
  title: pipelines node_run_verification.py
  resource: ../../backend/src/pipelines/api/routes/node_run_verification.py
- id: agent-invocation-verification
  title: shared_utilities agent_runs.py
  resource: ../../layers/shared-utilities/python/shared_utilities/agent_runs.py
- id: provenance-declarations
  title: assets provenance_declarations.py
  resource: ../../backend/src/assets/domain/provenance_declarations.py
- id: provenance-declarations-route
  title: assets routes/provenance_declarations.py
  resource: ../../backend/src/assets/api/routes/provenance_declarations.py
- id: seed-search-profile
  title: search profile seeder
  resource: ../../infra/custom_resources/seed_search_profile/handler.py
relationships:
- type: depends_on
  target: concept-event-driven-architecture
  evidence: extracted
- type: related_to
  target: openwiki/domains/assets/overview.md
  evidence: extracted
- type: related_to
  target: openwiki/domains/entities/overview.md
  evidence: extracted
provenance:
  extracted:
  - stamp_for_write builds the stamp an owner records for one write; contributions are kept only when the run verified.
  - An unverified run id is kept under unverifiedNodeRunId and the write is attributed to its principal with no contributions.
  - A verified agent run gives origin agent with the agent's own model as the single contribution; body contributions of an agent write are dropped.
  - GET /pipelines/node-runs/{nodeRunId}/verification returns the writerRun snapshot; agent runs are verified from the gateway-attested request context (shared_utilities.agent_runs).
  - PUT /assets/provenance-declarations accepts declarations only from DECLARERS (models-api, origin model).
  - search_projection flattens a stamp into provenance.* facets; the search profile seeder binds asset.generatedByModel, asset.generatedByProvider and asset.origin as filters and facets.
---
# Provenance stamps

Every artefact
version an owner writes — asset representations and metadata/segment versions, embedding sets,
entity metadata versions, entities and relationships — carries **one** provenance stamp, built by
the owning service with `shared_utilities.provenance.stamp_for_write` (models use
`stamp_for_model_write`). Rows, vectors and search documents refer to the version; they never copy
the stamp. The contract (definitions, golden fixtures, the frozen attestation bytes) lives beside
the schemas in `contracts/provenance/README.md` and `contracts/events/provenance.defs.schema.json`.

## What a stamp says

| Field | Meaning |
|---|---|
| `origin` | `pipeline`, `agent`, `model`, `user`, `system` or `connector` |
| `actor` | the pipeline, agent, user, api key, service or connector the write is attributed to |
| `writerRun` | for `origin: pipeline` only: the **verified** run (`executionId`, `nodeRunId`, pipeline and node with names as written, optional `manifestDigest`, `isTest`, `isDraft`) |
| `contributions` | a list of model invocations that produced the value (model, provider, prompt or `inlinePrompt`, parameters, `invokedAt`); a list because one written value can merge several calls (for example transcript plus vision for lower thirds) |
| `agentRun` | for `origin: agent`: the verified agent invocation and the user it acted for |
| `unverifiedNodeRunId` | a run id the caller claimed but the owner could not verify |
| `derivedFrom`, `producerLabel` | source artefacts; a presentation label only |

Names inside a stamp are snapshots (`nameAtWrite`). Renames are correlated through the owner's name
history (`ResourceRenamed` events), never by rewriting stamps.

## Attribution rules (the security-relevant part)

`stamp_for_write` decides attribution from what the owner can **verify**, not from the request body:

1. **Verified pipeline run.** The owner asks Pipelines
   (`GET /pipelines/node-runs/{nodeRunId}/verification`, IAM-only). A verified run returns the
   `writerRun` snapshot; the stamp is `origin: pipeline`, the pipeline is the actor, and the body's
   contributions are kept (deduplicated by invocation id).
2. **Verified agent run.** The owner reads the run the gateway attested in the request context
   (`shared_utilities.agent_runs.verified_agent_run_for`; only a service principal acting for the
   gateway client carries one). The stamp is `origin: agent`; the owner
   builds the single contribution itself from the agent's own model. Contributions in the body are
   dropped — a tool call's arguments are the model's words, not a record of calls.
3. **Unverified run id.** The write is attributed to its principal, the claimed id is kept as
   `unverifiedNodeRunId`, and **no contributions** are recorded.
4. **No run.** Attributed to the principal (`user`/`api_key` → `user`, `service` → `system`, or
   `connector`); contributions are dropped, so a person cannot label their own edit as model output.

A legacy single `generatedBy` block is accepted only for a verified run that sent no list, and only
as an identities-only contribution.

## Generated media saved from a model job

`POST /models/jobs/{jobId}/save` does not register the asset itself: the intake connector's
`ObjectIngested` does, so the default pipelines run. Before copying, Models **declares** the stamp
with `PUT /assets/provenance-declarations` (`{storageUri, producedBy}`); the registration that later
writes that URI records the declared stamp. Only allow-listed service principals may declare
(`DECLARERS`: `models-api`, origin `model` only), foreign `derivedFrom` sources are dropped, and a
refused declaration stops the save before any byte is copied. Pending declarations are kept in the
assets table under `TENANT#{t}#PROVDECL` and expire after 7 days; storage and retention per field are
tabled in `contracts/provenance/README.md`.

## Where stamps surface

- **Search:** `search_projection` flattens a stamp into `provenance.*` keyword fields (origin, actor,
  execution/run/pipeline ids and names, model ids and names, provider ids). The search profile
  seeder binds `asset.generatedByModel`, `asset.generatedByProvider` and `asset.origin` as filters
  and facets, so assets can be filtered by the model or provider that made them.
- **Lineage:** contributions and `ModelInvoked` project into the graph (inline prompts as
  `InlinePrompt` vertices). `GET /entities/representations/{representation_id}/provenance` reads a
  representation's stamp.
- **Frontend:** the asset and entity headers show how a generated item was made and who made it.

## Related

- [Assets domain](../domains/assets/overview.md), [Entities domain](../domains/entities/overview.md),
  [Pipelines domain](../domains/pipelines/overview.md), [Search domain](../domains/search/overview.md),
  [Models domain](../domains/models/overview.md), [Agents domain](../domains/agents/overview.md)
- [Event-driven architecture](event-driven-architecture.md)
