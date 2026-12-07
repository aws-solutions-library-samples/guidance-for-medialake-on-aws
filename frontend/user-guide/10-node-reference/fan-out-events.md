# Publish Event per Item

`fan-out-events` · latest **1.0.0** · runs as `lambda`

> Announces each item of a list as its own event, so another pipeline runs once per item. Does not wait: the run continues without knowing how the item pipelines end.

Announces each item of a list as its own event, so another pipeline runs once per item. Does not wait: the run continues without knowing how the item pipelines end.

### Wiring it up

1. In this pipeline, set **Topic** (e.g. `speaker-clips`), **List Path** to the list in the
   upstream data, and **Subject ID** to each item's asset or entity id
   (`{{item.asset_id}}` by default).
2. In the pipeline that processes one item, use a **Service Event Trigger** with service
   **Fan-out Items**, event **Fan-out Item**, and Detail Filter `{"topic": ["speaker-clips"]}`.
3. Read the item there as `{{nodes.<trigger>.output.params.item.<field>}}`.

### What is published

One `media-lake.fanout` / `FanOutItem` event per item:

```json
{"item": {…Item Data…}, "asset_id": "…", "topic": "speaker-clips",
 "fan_out_group_id": "fo_…", "fan_out_item_id": "fo_…:3", "fan_out_index": 3, "fan_out_total": 9,
 "execution_id": "<this run>", "pipeline_id": "<this pipeline>", "tenant_id": "…"}
```

### Choosing between this and a Map

Use this when each item's work is its own concern, with its own retries and failures, and
nothing downstream here needs it finished. There is no join: nothing in this pipeline
waits for the item pipelines, by design. When later steps need every item done, use an
in-pipeline iteration instead.

### Gotchas

- **Every item must name an asset or an entity.** A run is always about one. An item
  without one fails the step before anything is published.
- **Items URI** reads the list from S3 instead, such as HTTP Request's or List
  Operations' `items_uri`; only this run's objects can be read.
- All items are checked first; a bad item, a list over Max Items, or an item event over
  64 KB fails the step with nothing published. Send ids and S3 URIs, not content.
- A partial publish fails the step with the counts. A retry publishes again, and each
  item pipeline names its run from the item, so an item already started is not started twice.
- Find the item runs with `GET /pipelines/executions?fanOutGroupId=<fan_out_group_id>`, or
  open `executions_path` from the step's output; failed ones are listed too.
  `causeExecutionId=<this run>` also works, but it lists everything else the run started.
- Child runs count against the trigger hop limit, so pipelines that fan out to each
  other in a loop stop.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `input` |  | Upstream data holding the list to announce. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `announced` |  | What was published. Not a result: the item pipelines have not run yet. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `topic` | Topic | `text` | config |  |  | Names this stream of items. A consuming pipeline's Service Event Trigger (service Fan-out Items) filters on it: {"topic": ["<topic>"]}. |
| `itemsSourcePath` | List Path | `text` | config | `` |  | Where the list is in the upstream data, e.g. speakers or result.segments. Leave empty when the upstream data is the list. |
| `itemsUri` | Items URI | `text` | config | `` |  | An S3 URI of a list this run wrote, such as {{nodes.<step>.output.items_uri}} from HTTP Request or List Operations: a JSON list, or {items: [...]}. Takes precedence over List Path. Only this run's objects can be read. |
| `subjectKind` | Item Subject | `select` | config | `asset` |  | What each child run is about. Every item must name one. |
| `subjectId` | Subject ID | `text` | config | `{{item.asset_id}}` |  | The asset or entity id for each item. Use {{item.<field>}} to read it from the item, or a fixed id or {{nodes...}} reference when every item concerns the same one. |
| `detailTemplate` | Item Data | `json` | either | `{}` |  | What each child run receives as params.item. {{item.<field>}} reads from the item; leave empty to send the item as it is. Send ids and S3 URIs, not content: an item's event is capped at 64 KB. |
| `maxItems` | Max Items | `number (integer)` | config | `100` |  | A longer list fails the step with nothing published. 1–1000. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Announces each item of a list as its own event, so another pipeline runs once |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
