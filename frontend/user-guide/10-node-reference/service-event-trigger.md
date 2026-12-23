# Service Event Trigger

`service-event-trigger` · latest **1.0.0** · runs as `eventbridge`

> Triggers the pipeline when Media Lake service events occur, such as asset updates, schema changes, or pipeline completions, or once per item another pipeline's Publish Event per Item step announces.

Triggers the pipeline when Media Lake service events occur, such as asset updates, schema changes, or pipeline completions.

### Running once per announced item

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

### Reacting to reviews

Choose the **Reviews** service to start a run when a review is created, a subject is
decided, changes are requested, or an SLA is breached (`ReviewCreated`,
`ReviewSubjectDecided`, `ReviewChangesRequested`, `ReviewSlaBreached`).

A run starts on the review's one asset. A review with no single asset, such as an
identity merge (two assets) or an identity proposal (none), names no subject and starts
nothing.

A review that this pipeline opened itself (a Human Review or Identity Review step) never
starts it. The event is dropped and counted in the `TriggerSelfReviewDropped` metric.
Reviews opened by other pipelines still start it.

## Outputs

| Handle | Types | Description |
|---|---|---|
| `trigger` |  | Emitted when a matching service event occurs |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `service` | Service | `select` | config |  |  | The Media Lake service to listen for events from. Fan-out Items are the per-item events a Publish Event per Item step publishes; narrow them to one topic with Detail Filter, e.g. {"topic": ["speaker-clips"]}. The item arrives as params.item. |
| `event_types` | Event Types | `multiselect` | config | `[]` |  | Service event types to listen for. Options are populated based on the selected service. |
| `detail_filter` | Detail Filter | `json` | config | `{}` |  | Advanced EventBridge detail filter for fine-grained matching. Uses EventBridge content filter syntax. |
| `subjectExpansion` | Subject expansion | `select` | config | `none` |  | How a matching event becomes run subjects. 'none' (default): one run on the asset or entity the event names. 'segment_rows': for a MetadataAliasUpdated with grain=segment, one run PER ROW of the published lane version, each on an asset segment carrying the row's extent, the row as provenance and every lane's production version pinned. Refused (TriggerRejected) past the deployment's max_segment_row_fanout. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Triggers the pipeline when Media Lake service events occur, such as asset |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
