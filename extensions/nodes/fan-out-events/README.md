# Publish Event per Item

Announces each item of a list as its own event, so another pipeline runs once per item. Does not wait: the run continues without knowing how the item pipelines end.

## Wiring it up

1. In this pipeline, set **Topic** (e.g. `speaker-clips`), **List Path** to the list in the
   upstream data, and **Subject ID** to each item's asset or entity id
   (`{{item.asset_id}}` by default).
2. In the pipeline that processes one item, use a **Service Event Trigger** with service
   **Fan-out Items**, event **Fan-out Item**, and Detail Filter `{"topic": ["speaker-clips"]}`.
3. Read the item there as `{{nodes.<trigger>.output.params.item.<field>}}`.

## What is published

One `media-lake.fanout` / `FanOutItem` event per item:

```json
{"item": {…Item Data…}, "asset_id": "…", "topic": "speaker-clips",
 "fan_out_group_id": "fo_…", "fan_out_item_id": "fo_…:3", "fan_out_index": 3, "fan_out_total": 9,
 "execution_id": "<this run>", "pipeline_id": "<this pipeline>", "tenant_id": "…"}
```

## Choosing between this and a Map

Use this when each item's work is its own concern, with its own retries and failures, and
nothing downstream here needs it finished. There is no join: nothing in this pipeline
waits for the item pipelines, by design. When later steps need every item done, use an
in-pipeline iteration instead.

## Gotchas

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
