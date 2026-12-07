# Entity Workflow Launch contract

`entity-workflow-launch.schema.json` (draft 2020-12) — the **entity-context
payload** a Workflow-Trigger action slot sends when a reader launches it from an
entity page.

## What layer this is

This is the value of `input` on
`POST /v1/pipelines/{workflowId}/executions`. It is **not** the request
envelope and **not** an event.

```
POST /v1/pipelines/{workflowId}/executions
{ "input": <this document> }
```

`trigger_pipeline` puts `input` on the `PipelineTriggerRequested` message and
the trigger worker passes it through, so **this document is what a workflow
author's pipeline actually receives**. That is why the shape is closed and why
`placement` is a discriminator rather than something to infer.

## Who produces it

The **entity page renderer — in the browser, with the reader's own JWT.**

Not the entity service. The launch route is gated at the edge on
`pipelines:execute` and then applies `authorize("trigger", pipeline)` against
the caller, and a SigV4 service principal carries no claims: the pipelines
domain's `_SERVICE_ACTION_PERMISSIONS` maps `view` / `deploy` / `delete` only,
so `trigger` is denied to a service. A relay would therefore need either a
grant the entity service has no business holding or a forwarded bearer token,
and nothing in this repo forwards one.

So the division is:

| decision | who makes it | reads |
|---|---|---|
| may this reader be **offered** the action | entities domain, in `summary.actionSlots` | caller claims, the definition, the workflow-deletion projection |
| may this reader **run** this pipeline | pipelines domain, on the launch | caller claims, the pipeline row, per-pipeline grants, DEPLOYED status |

Each decision is made by the domain that owns the facts. The offer is
deliberately not the last word — see `contracts/entity-context-summary/README.md`
for the `pipelines:execute` / `trigger`-grant gap this leaves, which is filed
rather than papered over.

## Per-placement payload (normative)

Straight from the AC — *"header/section = entity; row = entity + target ref;
selection = entity + asset ids"* — and enforced by the schema's `allOf`, so a
launch cannot describe a placement the offer did not:

| `placement` | `sectionId` | `target` | `assetIds` |
|---|---|---|---|
| `header` | forbidden | forbidden | forbidden |
| `section` | **required** | forbidden | forbidden |
| `row` | **required** | **required** | forbidden |
| `selection` | **required** | forbidden | **required**, ≥1 |

`entity` and `view` are required for all four. `entity` is the **page** entity
even for `row` and `selection`, because the page is the context the author
placed the action in.

## Rules

1. **Identifiers only, never resolved content.** A pipeline runs
   asynchronously and must read current state through the platform's own APIs
   rather than trusting a snapshot taken at click time. A payload carrying
   entity field values would also hand a workflow data the *reader* could see
   but the workflow's execution role may not.
2. **`slotId` is a render key, not a capability token.** It is echoed for
   traceability and is never trusted: the pipelines domain authorizes on the
   caller's claims and grants, and the entity plane re-evaluates the whole
   intersection from the currently active definition on the next page open.
3. **`view` records which definition offered the slot.** A view republished
   between page load and click changes the action set; without `{scope,
   version}` a workflow author auditing an unexpected run cannot tell which
   version's slot fired.
4. **`target.kind` is explicit.** A relationship table's row names a
   counterpart *entity*; an asset table's row names an *asset*. A pipeline must
   not have to guess from the id's shape.
5. **`target.relationshipId` is present when the row has one**, because a row
   *is* a relationship in both tables and the same counterpart may be linked
   twice under different types — so the counterpart id alone does not identify
   the row the reader clicked.
6. **`assetIds` is non-empty.** The renderer disables the selection toolbar on
   an empty selection rather than sending `[]`, which a pipeline would have to
   read as either "none" or "all".

## Fixtures

`fixtures/{header,section,row,selection}.valid.json` — one per placement.
`fixtures/fallback-rung.valid.json` — the generic-fallback page, whose
`view.scope` / `view.version` and `entity.entityTypeId` are all explicitly
`null`. That rung places no slots, but the block must stay representable or a
loose V1 record could not be launched from at all.
