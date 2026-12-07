# Pipeline Event Trigger

`pipeline-event-trigger` · latest **1.0.0** · runs as `eventbridge`

> Triggers the pipeline when another pipeline starts, completes, or fails execution.

Triggers the pipeline when another pipeline starts, completes, or fails execution.

## Outputs

| Handle | Types | Description |
|---|---|---|
| `trigger` |  | Emitted when the source pipeline's execution event fires. Carries the run's subject asset(s) (assetId, subjects) in the trigger-output/2 envelope. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `source_pipeline_id` | Source Pipeline | `select` | config |  |  | The Media Lake pipeline to monitor for execution events. Choose it by name; the pipeline id is what is stored. |
| `event_type` | Event Type | `select` | config |  |  | The pipeline execution event to listen for. |
| `include_output` | Include Output | `boolean` | config | `false` |  | Include the source pipeline's output data in the trigger payload |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Triggers the pipeline when another pipeline starts, completes, or fails |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
