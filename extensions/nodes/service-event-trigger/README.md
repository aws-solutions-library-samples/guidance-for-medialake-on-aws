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
