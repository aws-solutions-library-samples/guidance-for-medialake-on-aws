# Connector Event Trigger

Triggers the pipeline when connector events occur: connector lifecycle and sync events,
object changes, and (from 1.1.0) the TAMS store events a TAMS connector publishes.

## Event types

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

## Options

| Parameter | Default | Meaning |
|---|---|---|
| `event_types` | — | The event types to listen for (at least one). |
| `connectors` | any | Only events from these connectors. |
| `detail_filter` | `{}` | An EventBridge content filter on `detail` (never `tenant_id`). |
| `ordered` (1.1.0) | `false` | Run in order per source: matching events go to the pipeline's FIFO queue grouped by `event_group_id` (on EventsV2 a FIFO subscriber with `MessageGroupId` = the event's `EventGroupId`; without EventsV2 the trigger forwards with `MessageGroupId` = `event_group_id` and `MessageDeduplicationId` = `deduplication_id`), so the pipeline runs once at a time per group, in order. Only enveloped events can be ordered; an event without the two keys goes to the dead-letter queue. |
| `supersede_waiting` (1.1.0) | `false` | With `ordered`: while a group's run is in progress, the waiting events of the same type start one run, from the event with the greatest `head` (`TamsFlowSegmentsAdded`) or `available_from` (`TamsFlowSegmentsDeleted`), else the latest. |

1.0.0 is unchanged; a 1.1.0 trigger with both options off behaves as 1.0.0.
