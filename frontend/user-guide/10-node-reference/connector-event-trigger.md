# Connector Event Trigger

`connector-event-trigger` · latest **1.0.0** · runs as `eventbridge`

> Triggers the pipeline on connector events: lifecycle, sync, object changes and the TAMS store events. An ordered trigger runs once at a time per watched source.

Triggers the pipeline when connector events occur: connector lifecycle and sync events,
object changes, and (from 1.1.0) the TAMS store events a TAMS connector publishes.

### Event types

- Connector lifecycle and sync: `ConnectorSyncStarted`, `ConnectorSyncCompleted`,
  `ConnectorSyncFailed`, `ConnectorEnabled`, `ConnectorDisabled`.
- Objects: `ObjectIngested`, `ObjectUpdated`, `ObjectDeleted`, `DuplicateDetected`.
- TAMS store events: `TamsFlowSegmentsAdded`, `TamsFlowSegmentsDeleted`,
  `TamsFlowCreated`, `TamsFlowUpdated`, `TamsFlowDeleted`, `TamsSourceCreated`,
  `TamsSourceUpdated`, `TamsSourceDeleted`, `TamsSourceWatched`, `TamsSourceIdle` and
  `TamsRenditionsRefreshDue`. Each concerns one asset (the watched source's asset) and
  carries `connector_id`, `connector_type` and `provider` (`tams`), so filter on
  `provider: ["tams"]` in the detail filter to serve every TAMS connector of the tenant
  with one pipeline. Their contracts are `contracts/events/tams-*.schema.json`.

### Options

| Parameter | Default | Meaning |
|---|---|---|
| `event_types` | — | The event types to listen for (at least one). |
| `connectors` | any | Only events from these connectors. |
| `detail_filter` | `{}` | An EventBridge content filter on `detail` (never `tenant_id`). |
| `ordered` (1.1.0) | `false` | Run in order per source: matching events go to the pipeline's FIFO queue grouped by `event_group_id` (on EventsV2 a FIFO subscriber with `MessageGroupId` = the event's `EventGroupId`; without EventsV2 the trigger forwards with `MessageGroupId` = `event_group_id` and `MessageDeduplicationId` = `deduplication_id`), so the pipeline runs once at a time per group, in order. Only enveloped events can be ordered; an event without the two keys goes to the dead-letter queue. |
| `supersede_waiting` (1.1.0) | `false` | With `ordered`: while a group's run is in progress, the waiting events of the same type start one run, from the event with the greatest `head` (`TamsFlowSegmentsAdded`) or `available_from` (`TamsFlowSegmentsDeleted`), else the latest. |

1.0.0 is unchanged; a 1.1.0 trigger with both options off behaves as 1.0.0.

## Outputs

| Handle | Types | Description |
|---|---|---|
| `trigger` |  | Emitted when a matching connector event occurs |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `event_types` | Event Types | `multiselect` | config | `[]` |  | Connector event types to listen for. Select one or more. |
| `connectors` | Connectors | `multiselect` | config | `[]` |  | Filter by specific connectors. Leave empty to match events from any connector. |
| `detail_filter` | Detail Filter | `json` | config | `{}` |  | Advanced EventBridge detail filter for fine-grained matching. Uses EventBridge content filter syntax. |
| `ordered` | Run in order per source | `boolean` | config | `false` |  | Queue matching events on the pipeline's FIFO queue, grouped by the event's event_group_id (one group per watched source), so the pipeline runs once at a time per group, in order, and a redelivered event starts no second run. Only events that carry event_group_id and deduplication_id (the TAMS events) can be ordered; any other event is refused to the dead-letter queue. |
| `supersede_waiting` | Coalesce waiting events | `boolean` | config | `false` |  | While a run for a group is in progress, start the next run from the waiting events of the same type at once: the one with the greatest head (TAMS Flow Segments Added) or available_from (TAMS Flow Segments Deleted), else the latest. Requires Run in order per source. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Triggers the pipeline when connector lifecycle events occur, such as sync |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
