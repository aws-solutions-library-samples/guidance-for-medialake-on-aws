# Requeue Self

`requeue-self` · latest **1.0.0** · runs as `lambda`

> Starts this same pipeline again once per item, from a scheduled run only, so a scheduled sweep can hand each piece of unfinished work to a normal run.

Starts this same pipeline again once per item, from a scheduled run only. A
scheduled sweep can then hand each piece of unfinished work (for example each live
hour whose last window never closed it) to a normal run of the pipeline, with that
item's own state group.

- **Addressing.** The step never takes a pipeline id or name. It starts the pipeline
  it runs in, on that pipeline's trigger queue, whose name the deploy worker gives it
  (`PIPELINE_TRIGGER_QUEUE_NAME`). Redeploy after a rename and the name follows.
- **Items.** `items` is a reference to a list (`{{nodes.classify.output.stale}}`), at
  most `max_items` (500). Each item is an object with an `assetId`, which becomes the
  run's subject, while the whole item becomes its params; a plain asset id string also
  works. An empty list starts nothing and returns `started: 0`.
- **Only from scheduled runs.** Set `runOrigin` to the trigger's origin kind,
  `{{nodes.<trigger alias>.output.origin.kind}}`. The step refuses unless it equals
  `requireOrigin` (`schedule`). The runs it starts are `spawned`, so they can never
  re-queue again. Validation (`PIPE_041`) refuses a pipeline that has no
  `schedule-trigger`, another `requireOrigin`, or a literal `runOrigin`.
- **Duplicates.** A step retry after a partial batch failure re-sends items under new
  execution names. Pair the step with `settings.state.singleFlight`, so a duplicate
  waits for the first run of its group and then finds the work done.

Output `result`: `started` and `execution_names`.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `trigger` *(required)* |  | Any upstream step. The items come from the Items setting. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `result` |  | How many runs were started, and their execution names. |
| `failure` |  | Emitted when the run is not a scheduled run, the list is longer than Max Items, an item has no assetId, or the pipeline's trigger queue does not exist. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `items` | Items | `text` | config | `` |  | The list to start one run per item for, as a reference such as {{nodes.classify.output.stale}}. Each item is an object with an assetId (the run's subject; the whole item becomes the run's params) or an asset id string. |
| `max_items` | Max Items | `number (integer)` | config | `500` |  | Refuse a list longer than this (1 to 500). |
| `requireOrigin` | Run Only From | `select` | config | `schedule` |  | The start origin a run must have for this step to re-queue. Only scheduled runs may: re-queued runs are spawned, so they can never re-queue again. |
| `runOrigin` | This Run's Origin | `text` | config | `` |  | A reference to the trigger's origin kind, {{nodes.<trigger alias>.output.origin.kind}}. Validation refuses a literal value. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Starts this same pipeline again once per item, from a scheduled run only, |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
