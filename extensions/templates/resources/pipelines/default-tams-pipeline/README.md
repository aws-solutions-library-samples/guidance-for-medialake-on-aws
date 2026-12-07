# Default TAMS Pipeline

The media path of a TAMS connector's watched sources. The connector receives the store's webhooks (or polls it), translates each delivery into one event per watched source, and publishes it to the event bus; this pipeline runs on those events. It names no connector, so one install serves every TAMS connector the tenant has.

Three triggers start it:

- `segments`: `TamsFlowSegmentsAdded` with `head_moved` true. Ordered, so the pipeline runs once at a time per watched source, in order, on its FIFO queue; `supersede_waiting` starts the next run from the waiting event with the greatest head.
- `idle`: `TamsSourceIdle`, ordered. A quiet source lets the timeline report stalled; a complete one closes its timeline and its last derived range.
- `purged`: the assets service's `AssetPermanentlyDeleted` for a TAMS derived asset (`connector_type` tams and a non-empty `source_asset_id`). Unordered.

A run does not know which trigger matched, so `route` branches on `origin.triggeredBy`. A purge goes to `purge` (Derived Source Purge), which deletes the derived asset's own store Source and Flows, only those this deployment tagged for that asset. Every TAMS event goes to `timeline` (Live Source Timeline): it writes the source asset's timeline, mints and times the derived assets the head moved through (at most 24 a run; the next run continues), and says which have write-back. `write` (Derived Source Write) then appends the derived assets' own store Source segments by reference, skipping any asset without write-back with no store request; `attach` (Derived Source Attach) registers that Source as the derived asset's rendition once its range is covered, and does nothing otherwise.

`appendBatchSegments` on `write` is 1: the derived asset's own store Source is appended on every run and stays at the live edge. A higher value (at most 25) appends only when the head has moved that many segments since the last batch point, when a range opens, and always when it closes; the Source then lags by up to that many segments.

Retry policies are declared per node: 3 attempts at 30 seconds with backoff 2, 8 for `write` (a closing append, about 2 hours), 24 at 5 minutes for `purge`. The pipelines service does not yet store a node's retry policy on create or update, so a deployed run uses its default retrier (3 attempts) and the error-class retriers until it does.

Installs with the TAMS Webhook Pipeline as the TAMS Default Pipelines package. Not installed by default.
