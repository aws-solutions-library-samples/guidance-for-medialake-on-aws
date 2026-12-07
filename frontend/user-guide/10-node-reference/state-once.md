# State Once

`state-once` · latest **1.0.0** · runs as `lambda`

> Continues on First the first time a run of a state group reaches it and on Duplicate every later time, so a pipeline does something once per group.

Continues on **First** the first time a run of a state group reaches the step and on
**Duplicate** every later time, so a pipeline does something once per group: one "new
live source" notification per TAMS source, or one expensive enrichment per entity.

- **Needs pipeline state.** The pipeline declares `settings.state` with the `pipeline`
  scope enabled, and a group key (`settings.state.groupKey`, for example
  `{{trigger.params.source_asset_id}}`), or the step sets **Group**.
- **How it decides.** The node writes the pipeline-state document of its `once` slot
  with `expected_revision=0`, which the store applies only when the document does not
  exist. Two runs of one group racing each other produce exactly one First; no lock is
  held. The losing run reads the marker back and reports which execution was first.
- **Window.** The marker lives for the pipeline scope's `ttlDays`; once it expires the
  next run is First again. For a long window (up to 1,095 days) keep the scope's
  `maxDocumentBytes` at 128 KiB or less, which validation requires for long TTLs.
- **Reset.** Deleting the pipeline, or raising `settings.state.epoch`, removes the
  markers.
- **Sharing.** Map the slot to a document name with `state_documents: {"once": "<name>"}`
  to give two State Once steps separate markers (or the same one).
- **Never reused.** Step replay never reuses this step's output: a reused First would
  skip the write.

Outputs: `first` and `duplicate` carry `outcome`, `group`, `first_execution_id`,
`first_at` and `revision`. An unwired output ends the run successfully on that outcome
("continue only on First").

## Inputs

| Handle | Types | Description |
|---|---|---|
| `trigger` *(required)* |  | Any upstream step. Its data is not read: the group comes from the run's state group or the Group setting. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `first` |  | The first run of this group (or the first after the marker expired): this run wrote the marker. |
| `duplicate` |  | An earlier run of this group already wrote the marker; it names that run. |
| `failure` |  | Emitted when the pipeline keeps no state, the run has no group and no Group is set, or the state store cannot be reached after retries. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `group` | Group | `text` | config | `` |  | The state group to dedupe on, for example {{nodes.window.output.params.source_asset_id}}. Empty uses the run's own state group (settings.state.groupKey). |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Continues on First the first time a run of a state group reaches it and |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
