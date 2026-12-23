---
type: Domain Topic
title: Entity views
description: The entity-views API for authoring, publishing, resolving and re-validating the view definitions that shape how an entity type's page renders.
status: draft
owners:
- media-platform
sources:
- id: views-api-handler
  title: backend/src/entities/views_api/handler.py
  resource: ../../../backend/src/entities/views_api/handler.py
- id: views-rbac
  title: backend/src/entities/views_api/rbac.py
  resource: ../../../backend/src/entities/views_api/rbac.py
- id: views-routes
  title: backend/src/entities/views_api/routes
  resource: ../../../backend/src/entities/views_api/routes
- id: views-repository
  title: backend/src/entities/infra/views_repository.py
  resource: ../../../backend/src/entities/infra/views_repository.py
- id: view-definitions
  title: backend/src/entities/domain/view_definitions.py
  resource: ../../../backend/src/entities/domain/view_definitions.py
- id: view-semantics
  title: backend/src/entities/domain/view_semantics.py
  resource: ../../../backend/src/entities/domain/view_semantics.py
- id: view-drift
  title: backend/src/entities/domain/view_drift.py
  resource: ../../../backend/src/entities/domain/view_drift.py
- id: view-overview
  title: backend/src/entities/domain/view_overview.py
  resource: ../../../backend/src/entities/domain/view_overview.py
- id: view-generation
  title: backend/src/entities/domain/view_generation.py
  resource: ../../../backend/src/entities/domain/view_generation.py
- id: wizard-rules
  title: backend/src/entities/domain/wizard_rules.py
  resource: ../../../backend/src/entities/domain/wizard_rules.py
- id: view-readopt
  title: backend/src/entities/domain/view_readopt.py
  resource: ../../../backend/src/entities/domain/view_readopt.py
- id: view-update-availability
  title: backend/src/entities/domain/view_update_availability.py
  resource: ../../../backend/src/entities/domain/view_update_availability.py
- id: entity-errors
  title: backend/src/entities/domain/errors.py
  resource: ../../../backend/src/entities/domain/errors.py
- id: revalidate-handler
  title: backend/src/entities/workers/revalidate_views/handler.py
  resource: ../../../backend/src/entities/workers/revalidate_views/handler.py
- id: revalidate-sweep
  title: backend/src/entities/workers/revalidate_views/sweep.py
  resource: ../../../backend/src/entities/workers/revalidate_views/sweep.py
- id: entity-stack
  title: infra/stacks/entity_service_stack.py
  resource: ../../../infra/stacks/entity_service_stack.py
---

# Entity views

## Overview

A view definition describes how the page of one entity type is laid out: its sections, bindings and
actions. The Entities service stores definitions, validates them, publishes them as immutable versions,
resolves the active one for each page open, and re-checks published views when schemas or workflows
change. A separate Lambda function serves `/entity-views`, in `backend/src/entities/views_api/`, over the
same domain layer as the entities API.

## Rules and behaviour

### Rows and scopes

The `entity-views` table holds, per entity type, rows under `VIEW#{entityTypeId}#`.

| Row | Content |
|---|---|
| `DRAFT` | At most one draft, with an integer `revision` that every save increments. |
| `VERSION#{n}` | An immutable published version, kept indefinitely. |
| `ACTIVE` | A pointer with an embedded copy of the active body and its version number. |
| `FLAGS` | The drift plane's conclusions about the published view. |
| `WIZARD` | Saved wizard answers. |
| `REBUILD` | A regenerated candidate draft. |

The partition is `TENANT#{tenantId}` for a tenant view and `SYSTEM` for a platform view, the shipped
defaults that every tenant can resolve. The wire `scope` is `platform` or `tenant`, and the store's
vocabulary never reaches the wire. A write with `scope: platform` is accepted only from the deploy-time
system installer (a service principal acting as the installer). Any other caller receives `ENTITYVIEW-005`.
The `?scope=platform` selector reads or writes the system partition on routes that take no body.

### Authoring

| Route | Permission | Behaviour |
|---|---|---|
| `POST /entity-views` | `entity-views:create` | The body is the definition. It passes the structural gate (JSON Schema validation, path and body agreement, the platform fence, an unknown-type check), then lands as the draft through a conditional create. A draft that already exists is `ENTITYVIEW-004`. A service principal that re-sends an identical document gets 200 with the existing draft, so an interrupted template import can be replayed. |
| `PUT /entity-views/{type}/draft` | `entity-views:update` | The body is `{revision, definition}`. A stale revision is `ENTITYVIEW-003` and carries the current revision. Conflicting drafts are never merged. |
| `DELETE /entity-views/{type}/draft` | `entity-views:delete` | Deletes the draft only. |
| `GET /entity-views` | `entity-views:list` | The tenant's draft and active rows, without bodies, cursor-paged. |
| `GET /entity-views/{type}` | `entity-views:read` | One type's draft and active summary. `ENTITYVIEW-006` when it has neither. |
| `GET /entity-views/overview` | `entity-views:list` | One row per entity type, with status, resolution truth, lineage and drift flags. The join is a full outer one, so a view for an unknown type still appears. |
| `GET /entity-views/{type}/versions` | `entity-views:read` | The version history, newest first, without bodies, with the current one marked. |
| `GET /entity-views/{type}/template-diff` | `entity-views:read` | Whether the source template is current, the diff against its newest release, and whether re-adopting is allowed and what blocks it. |

Reads additionally pass an any-of check in the handler against the four management permissions.

Validation has two stages. The structural stage checks the document against
`contracts/entity-view-definition/` (error `ENTITYVIEW-001`, with field-level errors). The semantic stage
(`domain/view_semantics.py`) judges meaning against the type's fields, the relationship registry, the
component catalog and the workflow projection. It returns findings, each with a distinct `ENTITYVIEW-0xx`
code, a dotted JSON path and a severity. Blocking findings refuse the write (`ENTITYVIEW-010`, 422), and
warnings are reported and allowed. The same validator runs on editor saves, the public create and update
path, the publish gate, the wizard and AI generation, and the revalidation worker.

A `relationship-table` section draws the linked entity's name, then the columns its
`relationshipProfile.tableColumns` lists, in that order. Each column has a `source`:

| Source | The cell shows | Keys |
|---|---|---|
| `type` | The linked entity's type name, for a table that mixes types. | none |
| `target` | A field of the linked entity. | `fields` |
| `edge` | A field of the link. | `fields` |
| `length` | The time between a start and an end field of the linked entity. | `fields` (start), `endFields` |
| `linked` | Who made the link, and when. | none |

`fields` and `endFields` are lists tried in order, and the cell shows the first that has a value, so one
"Start" column serves interviews (`startTime`), stories (`startAt`) and events (`startsAt`). Every column
takes an optional `label` for its header. A table holds at most 12 columns and a list at most 6 names. A
profile without `tableColumns` draws one `edge` column per `edgeFields` entry. No column is added that
the definition does not list, so who made a link shows only when a `linked` column is authored. While
`hideEmptyFields` is on, a field column no loaded row fills is left out, and so is the `type` column
while every loaded row is one type.

The table measures its own width, not the window's
(`frontend/src/features/entities/view-renderer/relationships/RelationshipTableSection.tsx`). Under
30rem it draws no header row: each row is the name on its own line, then each value that is not empty
with its column header in front of it. A time inside an interview's range, from its start up to its
end, is a link that opens the programme there; the end itself is text. An empty cell is a dash that
reads "Not recorded". A value that is an instant, such as a story's start, is drawn as the reader's
local date and time; a calendar day stays a date. A group with one member left on the page, because
the others hid themselves when empty, does not draw its label above that member
(`frontend/src/features/entities/view-renderer/GroupBand.tsx`).

A section with no `label` takes a default heading
(`frontend/src/features/entities/view-renderer/sectionHeading.ts`): a relationship list its
relationship's default, a fields section bound to one field that field's humanized name, any other
fields section "Details", and `entity-graph` or `graph-launcher` "Related entities". Only a section
with none of these reads the fallback word "Section".

The semantic stage judges the list in `backend/src/entities/domain/view_semantics.py`: an `edge` name
the relationship does not declare is `ENTITYVIEW-028`, the same rule as `edgeFields`; a `target` or
`length` list (start or end) in which no name is declared by any entity type the rows can be is
`ENTITYVIEW-049`, and one declared name is enough, since the others are alternatives for other types;
and `tableColumns` on a component other than
`relationship-table` is the inert-configuration warning `ENTITYVIEW-012`. The wizard prunes an `edge`
column's unknown names the way it prunes `edgeFields` (`backend/src/entities/domain/wizard_rules.py`).

For `ENTITYVIEW-049` the gate reads the field summaries of the types the rows can be, off their
catalog rows, tenant partition first and then the system one
(`backend/src/entities/infra/semantic_resolution.py`). It does so only when a definition authors a
`target` or `length` column. A type with no row or no summary is not installed and is left out of the
judgement: when every reachable type is known and none declares a name in the list the rule refuses
(`ENTITYVIEW-049`); when some are unknown and no known type declares one it is only a warning
(`ENTITYVIEW-050`, a separate advisory code) naming the types that were not checked, so a misspelt
name is visible without refusing a column meant for a type installed later; when a known type
declares one, or no reachable type is known, nothing is reported. Types are never filled in from the
shipped catalogue. The designer draws the warning under the column's field list
(`frontend/src/features/entity-view-builder/components/inspector/TableColumnsEditor.tsx`). The rule
never counts `asset`: an asset is not an entity type, so a row whose counterpart is an asset has no
entity fields to show.

### Lifecycle

```mermaid
stateDiagram-v2
    [*] --> Draft: create
    Draft --> Draft: save with revision
    Draft --> Active: publish
    Active --> Active: publish again or rollback
    Active --> Archived: archive
    Archived --> Active: rollback
    Draft --> [*]: delete draft
```

The diagram shows a type's view moving between a draft, an active version and the state with no active
view. A published version stays in the history in every state.

| Route | Permission | Behaviour |
|---|---|---|
| `POST /entity-views/{type}/publish` | `entity-views:publish` | One transaction mints the `VERSION#{n}` row (n is the highest version plus 1), swaps the `ACTIVE` pointer and consumes the draft, conditioned on the draft's revision. The draft passes the structural and semantic gates first. Losing the version race twice is `ENTITYVIEW-008`. A save that lands mid-publish rejects the transaction (`ENTITYVIEW-003`). It emits `EntityViewPublished`, with the superseded version and author when a prior active view existed. |
| `POST /entity-views/{type}/archive` | `entity-views:publish` | A guarded delete of the `ACTIVE` pointer. The version history stays. It emits `EntityViewArchived`. |
| `POST /entity-views/{type}/rollback` | `entity-views:publish` | Body `{version}`. It writes a new `ACTIVE` snapshot from that version's stored body and mints no new version. It validates the body structurally and skips the semantic gate as a block, so an operator can always recover. It emits `EntityViewRolledBack`. |

There is no delete route for an active view. Archive is how it leaves service.

### Resolution

`GET /entity-views/resolve?entityType={id}` (`entities:read`, not the management permissions) returns the
view for a page open. It walks at most two point reads and never answers 404:

1. the tenant's `ACTIVE` row;
2. the `SYSTEM` partition's `ACTIVE` row;
3. a fallback response, with a null `body`, `scope` and `version`.

Drafts never resolve. The response carries a strong `ETag` that names the rung: `tenant:{tenantId}:{type}:{version}`,
`platform:{type}:{version}` or `fallback:{type}:0`. The tenant id is part of the tenant tag, so a cached body
cannot revalidate as fresh in another tenant's session. The context summary of the entities API echoes the same
ladder.

### Guided creation

The wizard plans a draft from the type's schema and the author's answers, with no model call. Every planned
section names the schema signal that produced it, such as a field declared as `geoPoint`, a date or time field,
or an interval. A section the archetype ships and the type cannot bind is kept and marked hidden with the reason.
The same rules and answers always produce the same draft.

| Route | Permission | Behaviour |
|---|---|---|
| `POST /entity-views/wizard/plan` | `entity-views:create` | Returns the recommendation. It writes nothing. |
| `POST /entity-views/wizard/draft` | `entity-views:create` | Plans again from the same answers and creates the draft from its own output. The client never sends a definition. |
| `POST /entity-views/wizard/generate` | `entity-views:create` | A model call whose output must pass the publish gate. It gets one repair turn and then falls back to the deterministic archetype draft, so the result is always valid. The service, not the caller, records the draft as generated. |
| `GET /entity-views/{type}/wizard`, `PUT /entity-views/{type}/wizard`, `DELETE /entity-views/{type}/wizard` | `entity-views:create` | Save, resume and discard of the wizard answers, on their own revisioned row. A moved row is `ENTITYVIEW-033`, and absent progress is `ENTITYVIEW-037`. |

An unreadable archetype is `ENTITYVIEW-034` (503). A plan that declares values only a person can supply is
`ENTITYVIEW-035`, and an unknown excluded section is `ENTITYVIEW-036`.

### Rebuild

A rebuild regenerates a whole draft against today's schema into a `REBUILD` candidate row, which is not a draft, has
no revision, and resolves for nobody. The current draft and published versions stay untouched until the author accepts.

| Route | Permission | Behaviour |
|---|---|---|
| `POST /entity-views/{type}/rebuild` | `entity-views:create` | Re-runs the recipe that made the draft: a generated draft is regenerated with the model, a wizard draft is planned again from its stored answers. A template-sourced draft is refused and points to re-adoption through Templates. A hand-authored draft has no recipe. Both refusals are `ENTITYVIEW-042`. |
| `GET /entity-views/{type}/rebuild` | `entity-views:create` | Reads the candidate. `ENTITYVIEW-043` when none exists. |
| `POST /entity-views/{type}/rebuild/accept` | `entity-views:create`, and `entity-views:update` in the handler when a draft already exists | Promotes the candidate to the draft. |
| `DELETE /entity-views/{type}/rebuild` | `entity-views:create` | Drops the candidate. |

### Drift plane

Two workers keep the published views honest.

- `revalidate_views` takes Schema `BlockVersionPublished`, `BlockDeprecated` and `BlockArchived` events and
  workflow events (`PipelineCreated`, `PipelineCreatedFromTemplate`, `PipelineUpdated`, `PipelineDeployed`,
  `PipelineDeleted`) from one queue. It re-checks only the views that an event can invalidate and rewrites
  their `FLAGS` row. It maintains a local workflow-existence projection, and a workflow deletion triggers a
  re-check because it is the one transition that invalidates a published action slot. It is separate from
  `project_schema_types` so that a view the plane cannot read cannot dead-letter the type catalog.
- A sweep, on a schedule of `EntityViewDrift.SWEEP_SCHEDULE_HOURS` hours, re-checks every published view in
  every partition that has one, and verifies that the platform seed views exist. It corrects what a dropped
  event or a race left behind.

A flag is a conclusion with a severity. `attention` means that a tenant admin has something to fix, and `info`
means nothing is wrong or the problem is not theirs. The flag kinds are `stale-bindings`, `type-deprecated`,
`type-removed`, `workflow-missing` and `unchecked`. `unchecked` means the check could not be performed, so "no
findings" is never read as healthy. The metrics are in the namespace `MediaLake/EntityViews`.

### Template currency

A tenant view imported from a template can ask whether its source moved. The service reads the release through
the Templates gateway and renders six states, which differ from the Templates wire vocabulary: a retired source
is distinguished from an unavailable one, and `unknown` means the gateway failed, so an unreachable Templates
service is never shown as current. Before the service offers re-adoption it reads the release body. It refuses
platform-scope releases for any caller but the installer, and archetype releases that carry a required
placeholder with no value.

## Interfaces

| Route group | Permissions |
|---|---|
| Authoring, publish, archive, rollback, wizard, rebuild | `entity-views:create`, `:update`, `:publish`, `:delete`, `:list`, `:read` as listed above |
| `GET /entity-views/resolve` | `entities:read` |
| Health | `GET` `/entity-views/health`, `platform.observability:read` |

## Errors

| Code | HTTP | Meaning |
|---|---|---|
| `ENTITYVIEW-001` | 400 | The definition fails structural validation. |
| `ENTITYVIEW-002` | 422 | The definition names an unknown entity type. |
| `ENTITYVIEW-003` | 409 | A draft save used a stale revision, or a save landed mid-publish. |
| `ENTITYVIEW-004` | 409 | A draft already exists for the type. |
| `ENTITYVIEW-005` | 403 | A platform-scope write by a caller other than the installer. |
| `ENTITYVIEW-006` | 404 | The view or draft does not exist. |
| `ENTITYVIEW-007` | 400 | `scope` is neither `platform` nor `tenant`. |
| `ENTITYVIEW-008` | 409 | Publish lost the version race twice. |
| `ENTITYVIEW-009` | 403 | The caller lacks the required `entity-views` action. |
| `ENTITYVIEW-010` | 422 | Semantic validation failed. |
| `ENTITYVIEW-033` | 409 | The saved wizard answers moved under the write. |
| `ENTITYVIEW-034` | 503 | The archetype base could not be read. |
| `ENTITYVIEW-035` | 422 | The plan declares values only a person can supply. |
| `ENTITYVIEW-036` | 400 | An excluded section is not in the plan. |
| `ENTITYVIEW-037` | 404 | No saved wizard progress for the type. |
| `ENTITYVIEW-038` | 503 | The service could not confirm whether the type exists. |
| `ENTITYVIEW-042` | 409 | The view has no recipe that a rebuild could re-run. |
| `ENTITYVIEW-043` | 404 | No rebuild candidate exists. |

The semantic rules use further `ENTITYVIEW-0xx` codes, one per rule, defined in `domain/view_semantics.py`.

## Limits

| Limit | Value |
|---|---|
| Drafts per type and partition | 1 |
| Published versions kept | Unbounded |
| Resolution reads per page open | At most 2 |
| Generation repair turns | 1 |

## Related

- [Overview](overview.md)
- [Data model](data-model.md)
- [Events](events.md)
- [Schema](../schema/overview.md)
