# Batch Settled Trigger

`batch-settled-trigger` · latest **1.0.0** · runs as `eventbridge`

> Starts the pipeline once when every run of a batch (an Asset Bin action) has finished, on all its members, with everything those runs produced and the creator as the initiator.

Starts the pipeline **once per batch**, when every run of the batch has reached a terminal
state. A batch is the set of runs one Asset Bin action started (a run group: one run per
selected asset, segment or entity). "Done" means every run succeeded, failed, or never
started; the trigger fires then and not before, so a step after it sees the whole set.

The run it starts acts on all the members (`subjects[]`) and carries the batch under
`params.batch`: counts, per-member outcomes, and `produced[]` — every asset and
representation the member runs registered, which is what `request-download` zips. With no
`purposes` set on `request-download` (the shipped template sets none), an entry that names a
representation downloads that file at its produced version, and a bare entry takes the
entry's own purposes. A `purposes` set on the node would beat the entries. The
initiator (`origin.triggeredBy`) is the user who started the batch, so permission-gated
steps run as them, within the scopes they held when the batch was created.

Filter by `source_pipelines` to react to one pipeline's batches (the usual case: the
social-reframe pipeline's batches become one download). An empty filter reacts to every
pipeline's batches, including this pipeline's own if it is run from the Bin.

A later stage of batch settlement adds `upload_batch` (a set of uploads completing); the
`batch_kinds` option is already declared so a pipeline can opt in without a new trigger.

## Outputs

| Handle | Types | Description |
|---|---|---|
| `trigger` |  | Emitted when the batch settles |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `batch_kinds` | Batch Kinds | `multiselect` | config | `["run_group"]` |  | Which batches start this pipeline. run_group: an Asset Bin action (one run per selected asset, segment or entity). upload_batch is reserved for a set of uploads. Leave empty for any kind. |
| `source_pipelines` | Source Pipelines | `multiselect` | config | `[]` |  | Only batches whose runs were THIS pipeline (or these). Leave empty for every pipeline's batches — careful: that includes this pipeline's own batches if it is itself run from the Bin. |
| `produced_purposes` | Produced Purposes | `multiselect` | config | `[]` |  | Start only for batches whose runs produced a representation with one of these purposes (a batch of reframed social renditions: proxy/reframe). Leave empty to start for every batch of the selected pipelines, whatever they made. With source_pipelines empty, this is what keeps the trigger from reacting to every Bin action in the tenant. |
| `states` | Batch States | `multiselect` | config | `["settled", "settled_with_failures"]` |  | Start only for batches that settled in these states. 'settled' means every run succeeded; 'settled_with_failures' means at least one run failed or never started. |
| `min_members` | Minimum Members | `number (integer)` | config | `1` |  | Start only for batches with at least this many members. 1 starts for every batch, single-asset actions included. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Starts the pipeline once when every run of a batch (an Asset Bin action) has |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
