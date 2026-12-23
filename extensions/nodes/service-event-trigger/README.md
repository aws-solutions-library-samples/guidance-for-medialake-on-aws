# Service Event Trigger

Triggers the pipeline when Media Lake service events occur, such as asset updates, schema changes, or pipeline completions.

## Running once per announced item

Choose the **Fan-out Items** service and the **Fan-out Item** event, and set Detail Filter
to the topic the publishing pipeline's Publish Event per Item step uses:

```json
{"topic": ["speaker-clips"]}
```

Each item starts one run about the asset or entity the item names. The item itself is
`{{nodes.<this trigger>.output.params.item.<field>}}`; where it came from is under
`params.fan_out` (`fan_out_group_id`, `fan_out_index`, `fan_out_total`, and the
publishing `execution_id`). A run is named from the item, so an item announced twice
starts one run.

## Reacting to reviews

Choose the **Reviews** service to start a run when a review is created, a subject is
decided, changes are requested, or an SLA is breached (`ReviewCreated`,
`ReviewSubjectDecided`, `ReviewChangesRequested`, `ReviewSlaBreached`).

A run starts on the review's one asset. A review with no single asset, such as an
identity merge (two assets) or an identity proposal (none), names no subject and starts
nothing.

A review that this pipeline opened itself (a Human Review or Identity Review step) never
starts it. The event is dropped and counted in the `TriggerSelfReviewDropped` metric.
Reviews opened by other pipelines still start it.
