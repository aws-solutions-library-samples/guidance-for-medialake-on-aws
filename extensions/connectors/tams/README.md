# tams-connector

Media Lake's live-source connector for a Time-addressable Media Store (TAMS). One
connector watches many Sources of one store; each becomes one asset that plays live
while the Source grows and on demand once it is complete. The design is
the design notes.

## Included

- **Settings.** `integrationId` (a TAMS integration: endpoint and OAuth2 client
  credentials; immutable) and `completeAfterSeconds` (60–604800, default 3600).
  Capabilities `poll`, `sources`, `read_range`. Watched Sources are managed through the
  connector's sources API (`SOURCE#` rows), not through settings.
- **`tick`** (Scheduler, every minute) lists the watched sources and invokes the worker
  asynchronously with `observe` for each.
- **`observe`** resolves the Source's playable topology (muxed, or split video plus
  audio) with the shared TAMS topology rules, registers its asset once
  (`POST /assets` with the source location `source://{tamsHost}/{sourceId}`, falling back to
  `GET /assets/by-location`), and writes the asset's media timeline
  (`PUT /assets/{id}/media-timeline`): `start` is the earliest segment, `head` the
  latest segment end. It completes the asset (`end = head`) once the store's newest
  `segments_updated` is `completeAfterSeconds` old — so a finished Source is complete
  on its first observation — and reopens it (`end = null`) when `head` passes `end`.
  The result, or the failure, is saved on the `SOURCESTATE#` row.
- **`list_available_sources`** pages the store's Sources; `query` matches labels
  (case-insensitive, contains). A Source another Source collects is left out.
- **`read_range`** answers a live window (the newest `maxSegments` segments ending at
  the store edge) or a range (`[start, end)`), as tracks with codecs, picture size,
  frame rate, bandwidth, segment duration and the store's presigned segment URLs. At
  most 1500 segments per track; a longer range is answered from its start with the
  warning `RANGE_TRUNCATED`.
- Every platform call is SigV4-signed with the signed service identity
  (`identity_proof.py`, a byte-identical copy of the shared module).

## Reporting and metrics

What the worker reports about itself. It answers every failure as a result, so Lambda
`Errors` stays 0 through real failures; instead each action is counted on the shared
live-source metric set (`shared_utilities.live_sources.metrics`, EMF in
`MediaLake/Connectors`, dimension `ConnectorId` plus a bounded `Outcome` or `Kind`, never a
source): `SourceObservations{Outcome}`, `ObserveDurationMs`, `SourceHeadLagSeconds` (an
open source's head behind wall time, read on the connector's store clock), `StoreErrors{Kind}`, `ReadRangeRequests{Outcome}`,
`ReadRangeDurationMs`, `DerivedAssetsRegistered` (cuts this observation created, not repeat
registrations), `AnalysisWindowsAnnounced` (from the `PUT media-timeline` answer), `Ticks` and
`TickFanoutFailures`. Each `observe`, `read_range` and `release` also logs one
`worker.invocation` line (`invocation_object_key` = the `sourceRef`, `invocation_origin` =
`tick` for an observe the tick started or `api`, `invocation_outcome`,
`invocation_error_code`, `invocation_duration_ms`), which the connector's invocation stream
reads. The `SOURCESTATE#` row gains `succeeded_at`, `failure_count` (reset by a success),
`flow_ids`, `clock` and `analysed_until` (the assets service's window cursor). The worker's
role needs nothing new. The worker runs on the deployment's current Lambda layers, because it imports
`shared_utilities.live_sources.metrics`, which a worker created on an older shared-utilities
layer does not have.

The connector does not consume content: queued reconciliation and trigger
handling are not part of this package. The entry point accepts setup probes (`validateConfiguration` and
`resolveFlow`) and refuses content notifications. The package remains off
unless `TAMS_CONNECTOR_ENABLED=true`.

Creates TAMS sources for derived assets (`src/cut_store.py`). Capability
`create_derived_asset_sources`; settings `createDerivedAssetSources` (boolean, default
`false`) and `writeIntegrationId` (a second TAMS integration whose app client holds
`tams-api/read`, `tams-api/write` and `tams-api/delete` and never `tams-api/admin`; shown
only with the switch on). Both are mutable; the provisioner refreshes the worker role's
secret grants when the write integration changes. The worker needs `DEPLOYMENT_NAME` and
`dynamodb:DeleteItem` on its own partition.

- **Which cuts.** Only cuts `observe` registers from a derivation rule whose start is at
  or after `write_since` (the source's head at the first observation with the switch on).
  No backfill. Turning the switch off stops every write and clears `write_since`; copies
  in progress keep their rows and resume when it is turned on again.
- **What is written.** One new Flow under one new Source per origin Flow the topology
  probe resolved (a muxed origin gives three: the multi Flow and its video and audio
  members), with the origin's format, codec, container, essence parameters, bit rates and
  segment duration. The origin's segments over the cut's range are registered by
  reference (same `object_id`, `timerange`, `ts_offset`; never `get_urls` or
  `object_timerange`), boundary segments whole, at most 4 batches of 50 per cut per
  observation. Ids are UUIDv5 of `DEPLOYMENT_NAME`, tenant, asset and origin; every
  Source and Flow carries `medialake.asset_id`, `medialake.tenant_id`,
  `medialake.deployment`, `medialake.connector_id`, `medialake.origin_source_id`,
  `medialake.origin_flow_id`, `medialake.origin_label`, `medialake.cut_start`,
  `medialake.cut_end`, `medialake.role` (`cut` or `member`) and `flow_status`.
- **Attach.** Once every media Flow covers the cut's end, `flow_status` becomes
  `closed_complete` and the cut is re-registered with its own source location
  (`source://{store}/{cutSourceId}`): it plays from its own Source.
- **`forget_cut {assetId}`** (from the connectors service when the asset is purged):
  deletes the copy's Flows that carry this asset's and this deployment's tags, collector
  first, follows the store's delete requests from the tick (`CUTDELETE#` rows), then
  deletes the `CUTSTORE#` row. Media objects are never deleted.
- **`check_watchable {sourceRef}`** and `observe` refuse a Source this deployment created
  (`409 SOURCE_CREATED_BY_MEDIA_LAKE`); `list_available_sources` marks it
  `createdByMediaLake` and leaves its member Sources out. A Source another deployment
  created is an ordinary Source.
- **Search by id.** `list_available_sources` `query` also matches a fragment of the
  Source id (case-insensitive, contains), as Add source's "name or id" placeholder says.
- **Reporting.** `CutsWritten`, `CutSegmentsRegistered`, `CutWriteFailures{Kind}`,
  `CutsDeleted` and `CutGapSeconds` on the live-source metric set, and one
  `worker.invocation` line per copy step (`invocation_object_key` = the derived asset id).
  The `SOURCESTATE#` row gains `write_since` and `writing_cuts`.

## Webhook mode

Webhook-triggered ingest.
Capability `notify`; settings `ingestMode` (`poll`, the default, or `webhook`) and
`reconcileIntervalMinutes` (1–60, default 5, the tick's interval in webhook mode);
`pollIntervalMinutes` is shown in poll mode only and `writeIntegrationId` is always shown.
Webhook mode needs the write integration with `tams-api/read` and `tams-api/write` and never
`tams-api/admin` (a second integration check, purpose `webhook`). The connectors service
activates webhook mode off the request path; the worker keeps polling until its
subscription is committed. A connector starts in `ingestMode: poll`.

- **Webhook mode** (`src/webhook.py`, `src/notify.py`). The worker decides its mode from its
  own environment and `WEBHOOK#` row: webhook mode needs `HOOKS_QUEUE_URL` and a committed row
  (`active`, `repairing`, `degraded`). Then the tick queues one `sweep` per watched source and
  one `check` on the connector's hooks FIFO queue and calls no store, and the `observe` action
  queues a `sweep`; the queue's batches (`notify`) observe each hinted source once, skipping
  hints the state already covers and a `segments_added` within 5 s of the last observe.
- **The store webhook.** `webhook_activate` checks that the endpoint refuses a request without
  the key, then registers the webhook (six events, the watched sources' Source and Flow ids,
  `accept_get_urls: []`, header `x-api-key`, tags `medialake.deployment`, `.tenant_id`,
  `.connector_id` and `.role = connector-webhook`) and reads it back. `check` repairs it
  (gone, `error`, `disabled` while not paused, any field changed), and every `PUT` carries the
  whole configuration, the key and the tags. `webhook_deactivate` deletes it (10 s, no retry).
- **The key** lives only in the connector's key secret (`WEBHOOK_KEY_SECRET_ARN`) and is never
  logged, stored or put on a message. It is rotated every 30 days and on demand: one
  `PutSecretValue` writes the new key with the old key's grace end, and the store is switched
  at the first check at least 90 s later.
- **Pause** sets `WEBHOOK#.paused` and disables the store webhook; **resume** re-enables it
  with the current key.
- **Available from.** Every observe reports `availableFrom` (the latest first segment of the
  required flows; it only moves later) on the source and its cuts; `read_range` answers
  `410 MEDIA_NO_LONGER_IN_STORE` for a range the store no longer holds.
- **Reporting.** `WebhookNotifications{Kind}`, `WebhookNotificationsSkipped{Reason}`,
  `WebhookLagSeconds`, `WebhookStatusRepairs{Kind}`, `WebhookChecks{Outcome}`,
  `WebhookRotations` and `TamsStoreRequests{Mode}`. The `SOURCESTATE#` row gains
  `available_from`, `topology_source_ids` and `derived_from`.
- **Exposure.** Webhook mode puts a connector endpoint on the public hooks API, authenticated
  by the static `x-api-key` key (the TAMS standard's only delivery authentication). The user
  approved this as a deliberate deviation from the `builder-security` policy; the mitigations
  are in the design notes. Poll mode exposes nothing.
- **Operations** (leftover store webhooks after a delete or teardown, key rotation, what the
  states mean): `openwiki/runbooks/runbook-tams-webhooks.md`.

## Caller proof

- **Caller proof.** Every platform call also carries `X-ML-Caller-Proof`, a presigned
  `sts:GetCallerIdentity` URL, inside the signature beside the identity proof. The
  authorizer accepts connector-worker only from this connector's role, for its own tenant,
  once the deployment requires proofs from connector-worker (a deployment setting on main).

## Events and pipelines

The connector receives, translates and publishes; the TAMS pipelines process
(the design notes). Breaking: install the
**TAMS Default Pipelines** package (`tams-default-pipelines`) from the templates catalog, or
nothing writes a source's timeline, its renditions or its derived assets.

- **TAMS events.** Every TAMS store event type is one Media Lake event (`source:
  media-lake.connectors`): `TamsFlowSegmentsAdded`, `TamsFlowSegmentsDeleted`,
  `TamsFlowCreated|Updated|Deleted`, `TamsSourceCreated|Updated|Deleted`, plus the
  connector's `TamsSourceWatched`, `TamsSourceIdle {quiet | complete}` and
  `TamsRenditionsRefreshDue` (`src/tams_events.py`). Each concerns one asset (the watched
  source's), carries `event_group_id = {connector_id}:{source_ref}` and a deterministic
  `deduplication_id`, and goes through `shared_utilities.events.publish_ordered_events`.
  Capability `publish_events`: the role gains `events:PutEvents` on the platform bus,
  conditioned on that source and the eleven detail types, and `dynamodb:UpdateItem`;
  the worker needs `EVENT_BUS_NAME`. Where the deployment runs EventsV2 the platform also
  sets `EVENT_BUS_ARN` (and the grant covers the V2 bus), and the helper sends
  `event_group_id` / `deduplication_id` as `SystemMetadata.EventGroupId` /
  `DeduplicationId`; the worker code is the same either way.
- **Webhook mode, one event per delivery** (`src/translator.py`). Each hooks-queue
  delivery is published in the batch that receives it, one event per watched source it
  concerns (fan-out by `flowId` through `flow_ids`, then by `sourceId` through the scope
  Sources); no store read and no assets call. Only a playing flow's segment moves the
  cumulative `head` (`head_moved`) or `available_from` (`available_from_moved`); every
  catalogue event sets `renditions_requested_at`. A refused entry fails the rest of the
  batch, and a redelivery publishes the same `deduplication_id` and answer.
- **Poll mode and the tick** (`src/reconcile.py`, `src/poller.py`). The tick fans out one
  `reconcile` per watched source: poll mode reads the flow list and the first and latest
  segment of each playing flow (3 requests muxed, 5 split) and publishes at most one media
  event of each kind per poll and one catalogue event per changed top-level flow; webhook
  mode runs the same reads as the missed-segment sweep (publishing only when the store is
  ahead, never a catalogue event). Then `TamsSourceIdle` and `TamsRenditionsRefreshDue`
  (`renditionRefreshMinutes`, new: unset means 60 with webhooks and 10 when polling), and
  `observed_at`, `report_interval` and the copied store webhook check on every source.
  The tick still queues the store webhook's `check`; housekeeping stays in the connector.
- **Watching** (`src/register.py`): `observe` reads the source with
  `shared_utilities.tams.renditions.read_snapshot` and the rule (no topology probe),
  registers the asset with the playing rendition's id as the locator's `flowId`, stores the
  scope and publishes `TamsSourceWatched`. The pipelines' `source-renditions-refresh` node
  reports later scopes through `PUT /connectors/{id}/sources/{ref}/scope`.
- **`release`** publishes `TamsSourceIdle {complete}` (`observed_by: release`) at the last
  published head; **`republish`** ("Process again from") publishes one
  `TamsFlowSegmentsAdded` with `reprocess_from`.
- **Gone:** `cut_store.py`, `observe.py`, `notify.py`, the `CUTSTORE#` / `CUTDELETE#` rows,
  `forget_cut` and the `create_derived_asset_sources` capability; the derived assets' own
  store Sources are the Default TAMS Pipeline's. The store webhook subscribes to all eight
  TAMS event types and filters by Source only.
- **Metrics:** `TamsEventsPublished{Kind}`, `TamsEventsFannedOut`, `TamsEventsUnmatched`.

## Layout

| Path | What |
|---|---|
| `src/handler.py` | Entry point, action dispatch, response envelope, store client cache |
| `src/observe.py` | The observe action and the complete / reopen rule |
| `src/cut_store.py` | Store copies of derived assets: create, append, close, attach, forget |
| `src/tams_events.py`, `src/translator.py`, `src/reconcile.py`, `src/poller.py`, `src/register.py` | The TAMS events and who publishes them |
| `src/read_range.py` | The read result |
| `src/catalog.py` | Source listing and its cursor |
| `src/media.py` | Codecs, track profile, segment duration, liveness |
| `src/topology_probe.py` | Gathers a Source's Flow graph for the shared resolver |
| `src/platform_api.py` | Signed platform calls and the integration's credentials |
| `src/state.py` | `SOURCE#` / `SOURCESTATE#` / `CUTSTORE#` / `CUTDELETE#` / `WEBHOOK#` rows |
| `src/webhook.py` | Webhook mode: the mode rule and the store webhook's lifecycle |
| `src/notify.py` | Hooks-queue batches (the translator publishes webhook deliveries) |
| `src/store_metrics.py` | Store requests per invocation |

## Tests

```bash
./scripts/ci/connector-suites.sh tams/1.0.0
```

The tests use the in-memory store (`shared_utilities.tams.fake`) and moto, and import
the repository's shared-utilities source, which the deployed layer is built from.

## Versions

- **1.0.0** is the release baseline.
- **1.1.0** is a refactor with the same settings, capabilities and resource names, so a
  connector upgrades in place and can roll back. The worker's actions run from one table
  (`ACTION_TABLE` in `src/handler.py`), its inputs are read once into `WorkerInput`
  (`src/worker_input.py`), and the template declares `published_events`, the eleven TAMS
  detail types the worker's role may publish. `tests/test_characterisation.py` runs the same
  scripted scenario against 1.0.0 and 1.1.0 and requires equal answers, calls and rows.
- **1.2.0** adds the store clock. "Store clock" (`storeClock`: `tai`, the TAMS standard and
  the default, or `utc`) says how the store stamps media time, and "Clock offset (seconds)"
  (`clockOffsetSeconds`, -86400 to 86400) is added to the stamps to reach air time. The worker
  writes both on every watched source at each check (`clock`, `clock_offset_seconds`), and the
  TAMS pipelines read them there: `live-source-timeline` 1.0.1 writes the clock on the source
  and hour timelines and cuts each new hour on the real hour. On a TAI store that is 37 seconds
  later than before. Hours already cut keep their times, and the hour open when the clock
  setting changes may overlap or miss up to the difference once.
