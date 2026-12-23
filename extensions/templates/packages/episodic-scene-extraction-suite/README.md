# Episodic Scene Extraction Suite

Native scene extraction for episodic content, as one installable unit: the
window-enrichment prompt, the Scene entity type and its two relationship types, and the
pipeline that reads whole windows of shots with a vision model to find where a scene opens.

## Why this is a package

The pipeline body carries `{{ref:prompt.shot.window.enrichment}}`, and a cross-resource
reference resolves against the **logical ids of its own package**. A standalone pipeline
has no siblings, so that reference can never resolve: the import records `TEMPLATE-017`
against the resource rather than passing the literal through. That refusal is correct — a
pipeline created with the literal `{{ref:…}}` as its `promptId` deploys, runs, and fails at
execution against a prompt id that is not an id.

So this package is the only importable form of the pipeline, not a convenience wrapper.

## What it installs

| Logical id | Kind | Resource |
|---|---|---|
| `schema.scene.entity` | schema | `scene-entity-type` |
| `schema.rel.containsScene` | schema | `contains-scene-relationship-type` |
| `schema.rel.hasParticipant` | schema | `has-participant-relationship-type` |
| `schema.scene.segment` | schema | `scene-segment-schema` |
| `prompt.shot.window.enrichment` | prompt | `shot-window-enrichment-prompt` |
| `pipeline.episodic.scene.extraction` | pipeline | `episodic-scene-extraction-pipeline` |
| `pipeline.scene.extraction.routed` | pipeline | `scene-extraction-router-pipeline` |
| `view.scene` | entity-view | `scene-entity-view` |

Why the less obvious members are there:

- **`has-participant`** admits `scene` as an edge source. An endpoint naming a type the
  route does not admit is refused at link time, and the entity view binds the same type:
  the semantic gate refuses a binding whose endpoint set excludes the bound type
  (`ENTITYVIEW-020`).
- **`scene-segment-schema`** is what makes the `structure.scenes` lane writable. That lane
  is not seeded on a deployment; importing the schema claims the namespace and declares the
  `granularityPolicy` a segment-plane major needs (without one the import is refused
  `SCHEMA-046`).
- **Two pipelines.** `scene-extraction-router-pipeline` is the same graph started by the
  Content Routing labels instead of by hand. A graph whose `metadata-trigger` is not its
  only trigger node is refused (`PIPE_008`), so the manual and the unattended entry points
  cannot share one body.
- **`view.scene`** — without a page a scene resolves to the Generic Fallback View, because
  `resolve_view` returns `rung: "fallback"` with a null body for a type nothing configures.
  A suite that produces an entity owes that entity a page.

A range is resolved **when this package is published, not when it is imported** — the
winner is frozen into the release's `resolved_resources` and the import reads it back
without re-resolving, and the seeder skips an existing release rather than rewriting it.
So a package release is a snapshot of its dependencies, and fixing a resource body always
requires a new package release to carry it.

The prompt is not optional furniture: its forty label/image_ref segment pairs are the only
route a window's images reach the model, because the Models Service ignores
`input.messages` when a prompt is compiled.

## Prerequisites in the environment

The pipelines' nodes must be in the node catalog — `shot-window-plan`,
`analyze-shot-window`, `assemble-scenes` and `materialize-entity-graph`, alongside the
shot-detection and face nodes they reuse. Those arrive with a CDK deploy of
`PipelineNodeBuildStack` + `NodesServiceStack`, not with this import.

An asset needs a `proxy/viewing` representation (the default video pipeline registers it)
before a run can extract frames from it, and a `speech.diarization` namespace, which the
window pass reads its transcript from.

## Who is in a scene

The pipeline's face branch names the recognised public figures in the programme, and
`assemble-scenes` lists a person on a scene when their presence overlaps it. Each listed
person becomes a scene → person `has-participant` edge. `assemble_scenes` reports
`appearances_source`, so a run that named nobody says so. See the pipeline's README for
the details.

## Deploying a run costs IAM roles

One Lambda, and therefore one role, per node instance of a deployed pipeline. Each of the
two pipelines has twenty-nine nodes. Check the account's role headroom before
instantiating them.

The `has-participant` edge declares a free-text `role` (Participants 2.0.0). The scene pipelines write none on their scene-to-person links.
