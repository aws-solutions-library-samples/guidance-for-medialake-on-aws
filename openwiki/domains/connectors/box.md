---
type: Domain Topic
title: Box connector
description: How a Box connector copies the files of chosen Box folders (or the whole account) into a landing bucket of its own, keeps the copy in step with Box, reports what only Box knows to the asset, and what the platform checks when one is created or a folder is watched.
status: draft
owners:
- media-platform
sources:
- id: box-template
  title: extensions/connectors/box/2.0.0/template.yaml
  resource: ../../../extensions/connectors/box/2.0.0/template.yaml
- id: web-source-tree
  title: frontend/src/features/connectors/components/sources/AvailableSourceTree.tsx
  resource: ../../../frontend/src/features/connectors/components/sources/AvailableSourceTree.tsx
- id: web-sign-in-state
  title: frontend/src/shared/components/integrations/IntegrationSignInState.tsx
  resource: ../../../frontend/src/shared/components/integrations/IntegrationSignInState.tsx
- id: box-handler
  title: extensions/connectors/box/2.0.0/src/handler.py
  resource: ../../../extensions/connectors/box/2.0.0/src/handler.py
- id: box-files
  title: extensions/connectors/box/2.0.0/src/files.py
  resource: ../../../extensions/connectors/box/2.0.0/src/files.py
- id: box-walker
  title: extensions/connectors/box/2.0.0/src/walker.py
  resource: ../../../extensions/connectors/box/2.0.0/src/walker.py
- id: box-changes
  title: extensions/connectors/box/2.0.0/src/changes.py
  resource: ../../../extensions/connectors/box/2.0.0/src/changes.py
- id: box-facts
  title: extensions/connectors/box/2.0.0/src/facts.py
  resource: ../../../extensions/connectors/box/2.0.0/src/facts.py
- id: box-report-handler
  title: extensions/connectors/box/2.0.0/src/report_handler.py
  resource: ../../../extensions/connectors/box/2.0.0/src/report_handler.py
- id: box-copy-handler
  title: extensions/connectors/box/2.0.0/src/copy_handler.py
  resource: ../../../extensions/connectors/box/2.0.0/src/copy_handler.py
- id: box-hooks
  title: extensions/connectors/box/2.0.0/src/hooks.py
  resource: ../../../extensions/connectors/box/2.0.0/src/hooks.py
- id: box-webhooks
  title: extensions/connectors/box/2.0.0/src/box_webhooks.py
  resource: ../../../extensions/connectors/box/2.0.0/src/box_webhooks.py
- id: webhook-flow
  title: backend/src/connectors/api/webhook_flow.py
  resource: ../../../backend/src/connectors/api/webhook_flow.py
- id: box-notification
  title: backend/src/webhooks/domain/box_notification.py
  resource: ../../../backend/src/webhooks/domain/box_notification.py
- id: box-catalog
  title: extensions/connectors/box/2.0.0/src/catalog.py
  resource: ../../../extensions/connectors/box/2.0.0/src/catalog.py
- id: box-cleanup
  title: extensions/connectors/box/2.0.0/src/cleanup.py
  resource: ../../../extensions/connectors/box/2.0.0/src/cleanup.py
- id: delete-cleanup
  title: backend/src/connectors/infra/delete_cleanup.py
  resource: ../../../backend/src/connectors/infra/delete_cleanup.py
- id: box-stats
  title: extensions/connectors/box/2.0.0/src/stats.py
  resource: ../../../extensions/connectors/box/2.0.0/src/stats.py
- id: manage-stats
  title: backend/src/connectors/api/routes/manage_stats.py
  resource: ../../../backend/src/connectors/api/routes/manage_stats.py
- id: web-type-pages
  title: frontend/src/features/connectors/model/typePages.ts
  resource: ../../../frontend/src/features/connectors/model/typePages.ts
- id: web-box-overview
  title: frontend/src/features/connectors/components/box/BoxOverview.tsx
  resource: ../../../frontend/src/features/connectors/components/box/BoxOverview.tsx
- id: box-state
  title: extensions/connectors/box/2.0.0/src/state.py
  resource: ../../../extensions/connectors/box/2.0.0/src/state.py
- id: box-watch
  title: backend/src/connectors/domain/box_watch.py
  resource: ../../../backend/src/connectors/domain/box_watch.py
- id: manage-connectors
  title: backend/src/connectors/api/routes/manage_connectors.py
  resource: ../../../backend/src/connectors/api/routes/manage_connectors.py
- id: manage-sources
  title: backend/src/connectors/api/routes/manage_sources.py
  resource: ../../../backend/src/connectors/api/routes/manage_sources.py
---

# Box connector

## Overview

A Box connector copies the files of chosen Box folders, or of the whole Box account, into a
bucket Media Lake makes for that connector (its landing bucket), and keeps the copy in step with Box: new files, new versions, renames, moves and deletes.
The published S3 package, run as the connector's **ingest function**, registers each copy as an
asset of the Box connector itself (assets carry the Box connector's id, so filters and the delete
choices work on them). The Box connector never writes to Box. Version 2.0.0 is the landing shape;
1.0.0, which copied into another connector's bucket, is gone (a 1.0.0 connector is deleted and
created again).

Four functions run for each connector: the ingest function, and three of the connector's own. The **control worker** decides what to copy and what to
report: it runs the scheduled tick, walks folders, reads Box's change list, answers the sync and the
folder picker, and reports facts to assets. The **copy function** moves the bytes: one file per
queue message, through the shared copy engine with a Box byte source. The **report function** looks
for the asset of a file just copied and reports the file's Box facts to it (see Facts).

A Box account is an integration (one Box app and one Box user, signed in on the integration). The
connector holds no Box secret: the worker reads the integration's access token through the
integrations resolve route and reads it again after a 401, because the integrations service's own
refresher keeps it current.

## Rules and behaviour

### Settings

| Setting | Values | Fixed after create |
|---|---|---|
| `integrationId` | A Box integration | Yes |
| `ingestMode` | `poll` (default), or `webhook` (needs a webhook signing key on the Box account: see [Webhook mode](#webhook-mode)) | No |
| `pollIntervalMinutes` | Change list check in `poll` mode, default 1 | No |
| `reconcileIntervalMinutes` | Change list check in `webhook` mode (the safety check), default 5 | No |
| `include`, `exclude` | Patterns over the file's Box path, in the S3 connector's pattern rules | No |
| `onSourceDelete` | `keep` (default) or `trash` | No |
| `onSourceRename` | `follow` (default) or `keep` | No |
| `fullSyncSchedule` | `off` (default), `daily`, `weekly` | No |
| `maxCopyRuns` | Copy runs at once, default 8 | No |
| `boxCallsPerMinute` | One total for the whole connector, default 900 (Box allows 1,000 a minute per user). Each container's limiter gets `total // (maxCopyRuns + 1)`, at least 1: the copy runs that can run at once plus the control worker | No |
| `deepVerify` | Off by default | No |

Each watched folder has `importExisting` (default on) and `recursive` (default on). A folder's
reference is its Box folder id.

### Watching the whole account

The root folder ("All Files", id `0`) can be watched like any folder, and then every file of the
account is copied, including the files that sit directly at the root. Every item's
`path_collection` starts with the root, which is left out of the ancestor ids and paths a file
row stores: a file at the root has no ancestors, parent `0` and the path `/`, so its include and
exclude patterns match its bare name. A watched root is the outermost folder that covers every
file (`scope.covering_ref`): with `recursive` on it covers the whole account, with `recursive` off
only the files directly at the root. `importExisting` off records what the account holds without
copying it, as for a folder. The first walk, a sync and the scheduled full sync walk the whole
tree from the root; the change list, unwatching (`release`) and the copy function's check use
the same cover rule, so nothing else is special about the root. On one Box integration the root
is watched alone: see [Folder picker and the watch check](#folder-picker-and-the-watch-check).

Box allows no webhook on the root folder, but a folder's webhook also covers its subfolders. A
recursive root watch in webhook mode therefore keeps one webhook on each top-level folder; files
directly at the root stay on the change list. See [the root and webhook
mode](#the-root-folder-and-webhook-mode).

A pattern without `*`, `?` or `[` is a path prefix; the path has no leading slash, for example
Marketing/Spring/clip.mov. Exclusion wins.

### Where a copy lives

The copy goes to the connector's own landing bucket (the worker's `LANDING_BUCKET`) under the key
`{boxFileId}/{name at first copy}`, with no prefix, in the Standard class. A name
with a slash, backslash or control character has them replaced, and a name over 200 bytes is
shortened with its extension kept. The key is recorded on the file's row and never changes: a
rename or move in Box moves no bytes. Each copy carries the source copy tags
(`contracts/source-copy-tags`: system `box`, this connector's own id, file id, version id, and `medialake-copy-checksum` = `sha1:<hex>`). The
ingest function forwards them when it registers the asset, and the Assets service counts them only
because the connector they name is the connector the registering worker belongs to, so the Assets
service accepts facts from this connector only for an asset its own ingest function registered.

The landing bucket is versioned (the platform makes it so). A new Box version is copied to the same
key and the ingest function registers it as a new version of the same asset.

### State rows

All rows are in the connector's own partition of the connectors table.

| Row | Holds |
|---|---|
| `SOURCE#{folderId}` | The watched folder and its settings, written by the Connectors API |
| `SOURCESTATE#{folderId}` | `observed_at`, `report_interval` (seconds), `error`, `succeeded_at`, `failure_count`, the folder's name and ancestor ids, `initial_walk_at`, `last_walk_at` |
| `FILE#{boxFileId}` | Name, key, current and copied version, status (`baseline`, `queued`, `copied`, `failed`, `removed`), the covering folder, ancestor ids, path, asset id, retry fields, and `asset_update_error` (`{code, message, at}`) once an asset update gave up |
| `FACTS#{boxFileId}` | A marker that the file's facts still have to be reported |
| `FOLDER#{folderId}` | A folder that holds or sits above a file the connector has met |
| `COPY#{copyId}` | The copy engine's ledger |
| `STREAM#` | The change list position, the tick's lock, the last full sync, and while the connector is being deleted `closing_until` |
| `WALK#{jobId}` | A walk in progress: its queue and its cursor |
| `SYNCJOB#{syncId}` | The counters of a sync the platform asked for |

### What the worker does with one file

Every route to a file ends at one rule (`files.consider`), whether the file was met by a walk, the
change list or a webhook hint. It judges the file's state as Box reports it, never the kind of event.

| Situation | Result |
|---|---|
| No row, folder walked with `importExisting` off | Row `baseline`; nothing copied |
| No row | Row `queued`, a copy message sent |
| Row, the current version is already copied | Skipped. A changed name or path is recorded and queued as a fact |
| Row, a new version | Copy queued again at the same key |
| Row `baseline`, and the version changed | Copy queued (a change after the folder was watched) |
| Row `queued` for this version, queued less than an hour ago | Skipped. Older: queued again, its message was lost |
| Row `queued` over an hour, nobody met the file | The scheduled check queues it again (`files.requeue_stale`): at most 50 a check, oldest first, never a file the copy ledger shows `running`; `failed` files stay parked |
| Row `failed` for this version | Skipped, except in a sync or a retry |
| Trashed, deleted, moved out of every watched folder, or now excluded by a pattern | Row `removed`; a removal fact is queued if it was copied |
| Back in Box (restored) | Row cleared; the mark is cleared at the asset |

A file whose folder is not watched any more is left alone: unwatching keeps the assets and reports
nothing about them. A file never copied that is removed needs no report. See
[Unwatching a folder](#unwatching-a-folder) for the copies that are still queued or running.

### Folder walk

A walk lists a folder with the upstream Box API `GET /folders/{id}/items`, 1,000 items a page, depth first. It saves its
cursor (a stack of folder ids, the marker of the page being read, where the folder sits) after
every page, so it resumes. A run stops a minute before its Lambda would and invokes the next run.
The tick starts the first walk of a folder that has none and another run of a walk whose row has
not moved for 20 minutes. A web link is skipped. A tree with more than 20,000 folders waiting is
refused instead of truncated.

A walk starts for: a watched folder (`observe`, from the Connectors API), a sync, a folder event
(moved in, renamed, restored), an expired change list position and the scheduled full sync.

### Change list

The tick reads the upstream Box API `GET /events?stream_type=changes` from the saved position, a page of 500 at a time,
applying a page and saving its position before the next. One call covers every watched folder.
Box repeats events (the same event id two to four times) and lists a burst out of order. Every
event's `source` is a snapshot of the item as it was when it changed, and `source.sequence_id`
grows by one on every change to that item, so the snapshots are ordered by it, not by the order
of the page:

- repeated events are dropped by event id;
- a page is grouped by item, and only the snapshot with the highest `sequence_id` of each item is
  applied, directly (its status, name, path, version), with no call to Box;
- the last applied `sequence_id` is stored on the `FILE#` row (`seq`), and a snapshot whose
  sequence is not above it is skipped, which also covers a late event on a later page;
- the connector asks Box (`get_file`, `get_folder`) only when an event has no usable snapshot (no
  `source`, no `sequence_id`, an unknown status, no version or path). A trashed file is never asked
  for: it answers 404, and the snapshot's `item_status` is trusted;
- a new version is an `ITEM_UPLOAD` on a file id the connector already has a row for; a new file is
  an `ITEM_UPLOAD` with no row. The copy then reads the version it described with `?version=<id>`,
  so a later version cannot change the bytes mid-copy;
- a folder's snapshot says whether it was created, moved, renamed, restored or trashed. Its
  children get no events of their own, so a folder that a watched folder covers is walked (the
  subtree only; the walk is resumable) to refresh its descendants' paths. A folder that was trashed,
  deleted or moved out of every watched folder marks the files under it removed, using the
  `FOLDER#` rows to skip folders the connector never met.

A webhook hint ([Webhook mode](#webhook-mode)) carries ids only, so a hint is always answered by asking Box,
and the answer is held to the same `sequence_id` rule: a file's current state is applied only when its
`sequence_id` is above the one stored on the `FILE#` row, whichever of the change list and a hint met
the change first.

A position older than Box keeps events (about 21 days) is answered with a fresh position and a walk of every
watched folder. A lost sign-in, a rate limit that persists or a Box failure ends the tick before the
position moves, so the same events are read again.

### Copying

The copy function takes one message `{fileId, versionId, key, kind, attempt, syncId?, retryKey?}`.
It describes the file in Box, so it always copies the current version, then runs the copy engine:
a multipart upload in 128 MiB slices, eight at once, state in a `COPY#` ledger row. A run stops at
25 of its 30 minutes and queues the same message again. Sizes are always checked, and the whole
file's SHA-1 against Box for files under 5 GB, or any size with `deepVerify`; a mismatch removes
the upload.

| Outcome | What happens |
|---|---|
| Done | Row `copied`, a facts marker, the sync counted |
| Out of time, or a slice failed | The message is queued again (30 seconds after a slice error) |
| Failed (checksum, size, source changed, any error) | Tried again after 60 s, then 300 s; after three tries the row is `failed` with its reason and the sync lists it |
| The file left Box before it was copied | Row `removed`; not a failure |
| The Box sign-in was lost | The message waits 300 s and does not count against the file |

Each try uses its own ledger row, because a failed ledger row is final.

### Facts

The Assets service records a file's name, folder path, owner, dates, description and Box version
as the asset's source facts (`PUT /assets/{id}/source-facts`), with the Box `sequence_id` as the
ordering counter, and applies a removal itself. Every report also carries
`location: {key: "files/{fileId}", versionId: <Box file version id>, state}`, from which the Assets
service writes the asset's Original location (`box://files/{fileId}`, never read for bytes); `state` is
`available`, or `deleted` when Box removed the file. The asset is registered by the ingest function after the copy
lands, so each tick works up to 50 `FACTS#` markers: it looks the asset up by the copy's key under
this connector's own root (its id) and
reports, or waits (30 s, 1 min, 2 min, 5 min, 10 min between tries) and drops the marker after two days.
When it drops a marker it writes `asset_update_error` (`ASSET_NOT_FOUND`, or `ASSET_UPDATE_FAILED` when
the reports kept failing) on the `FILE#` row; `stats` counts these as `files.assetUpdateFailed` and
the `asset_update_retry` action marks them again.

Two other paths report sooner. After a copy lands, the copy function sends the **report function**
(queue `REPORT_QUEUE_URL`) `{fileId, attempt: 0}` with a 15 second delay. The report function reports
the file if its marker is still there, or sends itself `{fileId, attempt + 1}` delayed 15, 30, 60, 120,
300, 600 and 900 seconds, then 900 seconds again, until the marker is two days old. A rename, move,
trash or restore that arrives by webhook for a file whose row holds `asset_id` is reported in the same
run; if that fails the marker stays for the other two paths.

| Box change | Report |
|---|---|
| Copy, rename, move, new version | Name, path, owner, dates, description, `followName` (`true` when `onSourceRename` is `follow`) |
| Trashed, deleted, moved out | `removedAtSource: true` with `onRemoved` set to `onSourceDelete` (`keep` marks the asset; `trash` moves it to the trash) |
| Restored | `removedAtSource: false` |

The worker never holds a right to change or delete an asset. A 409 `SOURCE_FACTS_STALE` means a
newer report is stored and counts as done.

### Sync

`POST /connectors/{id}/sync` (one folder or all) calls the worker's `sync`. It walks the folders and
queues every file the ledger does not show as copied, plus failed files. The platform's job stays
running until the walk is done and every copy it queued has ended, so the failure list holds the
copies that failed. The worker reports after each page and at the end; the last copy to end sends the
final report. `sync_retry` queues the named files again; the key of a failure is the copy key.

`fullSyncSchedule` is the worker's own: when it is `daily` or `weekly` and due, the tick starts a
walk of every watched folder. It is not the platform's cron schedule, which belongs to the S3 batch
engine and is skipped for a type that runs its own sync.

### Folder picker and the watch check

`list_available_sources` takes an optional `parent` (the Connectors API forwards the `parent` query
parameter) and lists the folders inside it, from the root when none is named, a page at a time.
With no `parent`, the first page starts with the root itself:
`{sourceRef: "0", label: "All Files (whole Box account)", root: true}`, with no `parent`, then the
top-level folders. `parent=0` lists the top-level folders only. Files are never offered, at the root
or anywhere else. `check_watchable` answers whether a folder may be watched and the ids of the
folders that contain it; the root answers at once, with no ancestors.

When a folder is watched the Connectors API asks the worker to place it, then refuses, counting
the folders of this connector and of every other connector on the same Box integration:

| Refusal | When |
|---|---|
| 409 `ROOT_WATCH_OVERLAP` | The root is asked for while any other folder is watched |
| 409 `ROOT_WATCHED` | A folder (or the root, by another connector) is asked for while the root is watched |
| 409 `FOLDER_OVERLAP` | A folder inside, around or equal to a watched folder |
| 409 `TOO_MANY_FOLDERS` | The hundred-and-first folder of this connector (the root counts as one) |

Watching the same folder again on the same connector is its own re-watch, not an overlap. A
worker that cannot place the folder means the folder is not watched.

### Unwatching a folder

`DELETE /connectors/{id}/sources/{folderId}` removes the folder's `SOURCE#` row and sends the
worker `release`. Assets are never touched. For the files that only that folder covered (no
other watched folder covers them, by the folder ids on the file's row):

| Copy | What happens |
|---|---|
| Running | `release` marks its `COPY#` row failed, aborts its multipart upload, proves it gone and removes the row |
| Queued | The copy function reads the message, finds no watched folder over the file and makes no copy; if it had an upload open from an earlier run it aborts it |

A file that was never copied is then forgotten (its `FILE#` row goes), so watching the folder
again copies it; a file with an earlier copy goes back to `copied` with that copy's record. A
sync that queued the copy counts it as processed, not created, and a retry reports nothing. A
folder inside another watched folder leaves its files alone: the outer folder still covers them.

### Deleting the connector

The Connectors API calls the worker's `cleanup` before it marks the connector deleted
([Cleanup before delete](lifecycle.md#cleanup-before-delete)); the platform asks again until
the answer is `done`. Each call is bounded by its budget (at most 25 seconds) and resumes from
the rows themselves:

1. The `STREAM#` row gets `closing_until`, half an hour ahead and renewed by every call. While
   it is in the future the tick, `observe`, `walk`, `sync`, `sync_retry` and the copy function
   refuse or drop their work (`409 CONNECTOR_CLOSING`), and a walk in flight stops at its next
   page.
2. Every `COPY#` row is read. A running copy is marked failed (so no run can claim another part
   or finish it); its upload is aborted and listed to prove it gone, and only then is its row
   removed. A key that is not of the form `{fileId}/{name}` with the ledger row's own file id is
   never touched (the landing bucket is the connector's own, so no prefix is needed). An upload that cannot be proven
   gone keeps its row and the answer is not `done`. A denied or failed abort is a `500` and the
   delete can be sent again.
3. When no walk has saved its place for 90 seconds, `FILE#`, `FACTS#`, `FOLDER#`, `WALK#`,
   `SYNCJOB#` and `SOURCESTATE#` rows are removed a page of 500 at a time.
4. `STREAM#` stays with `closing_until` a day ahead and a DynamoDB TTL, so a tick that fires
   before the schedule is deleted finds the connector closed and writes nothing.

`SOURCE#` rows are the Connectors API's and go with its own delete. The copied objects, their
assets and the keep, detach or archive choice are unchanged: the platform applies the mode when
it publishes `ConnectorDeleted`, as for every connector. The connector's Box webhooks are deleted
between the copies and the sweep of the rows (they are named by the `SOURCESTATE#` rows the sweep
removes): a call answers `done: false` with `phase: webhooks` while one cannot be removed because Box
failed or limited the call, and the platform asks again. A webhook that cannot be removed from here at
all (the Box sign-in is lost, or the integration is gone) is left in Box, where the next delivery to
the revoked endpoint disables it; it does not hold up the delete. The worker's role gets `UpdateItem`
and `DeleteItem` in its own partition because the type declares `cleanup` (never `BatchWriteItem`: the permissions boundary does not allow it, so the sweep deletes row by row).

### Create and change rules

| Rule | Answer |
|---|---|
| `ingestMode: webhook` on create, or switching to it, and the Box account holds no webhook signing key, or its sign-in may not manage webhooks | 400 `WEBHOOK_INTEGRATION_INVALID`, `details[].field` `integrationId`, `reason` `WEBHOOK_KEY_MISSING` or `SCOPE_MISSING` |
| `ingestMode: webhook` and the deployment has no hooks API | 503 `WEBHOOKS_UNAVAILABLE`, field `ingestMode` |

The signing keys are on the integration, and the Connectors API never reads an integration's secret.
It asks the integrations service's connection test with the purpose `webhook_signing`
(declared in the template's `integration_checks`, required while `ingestMode` is `webhook`), which
answers only pass or fail with a reason: the Box probe fails with `WEBHOOK_KEY_MISSING` when neither
`webhookSigningKeyPrimary` nor `webhookSigningKeySecondary` is stored (a blank value does not count),
and with `SCOPE_MISSING` when the sign-in does not request `manage_webhook`. The check runs when a
connector is created in webhook mode and when it is switched to it, never on an edit that leaves
the mode alone. The probe never returns a key.

Box has no `setup` block, so its endpoint follows `ingestMode` (design E20): none in `poll` mode;
turning `webhook` mode on makes the hooks queue, key and endpoint and a hooks mapping on the control
function, turning it off removes them. Pause, resume and delete move the ingest trigger, the tick and
the endpoint together (see [provisioning](provisioning.md)). The worker's environment has
`LANDING_BUCKET`, the connector's own landing bucket.

### Stats

A type that declares `stats` answers `{"action": "stats"}` with a JSON summary of its own rows
for its page. `GET /connectors/{id}/stats` (permission `connectors:read`) invokes the worker
synchronously with a 10 second read timeout and passes the JSON through unread, so the platform
names no type. A version without `stats` answers 409 `CAPABILITY_NOT_DECLARED`; a worker that
fails is a 502 (`WORKER_FAILED`, or the worker's own 5xx), one that does not answer in time a 504
`WORKER_TIMEOUT`.

The Box worker reads only its own partition and writes nothing (it answers while the connector is
being deleted too):

| Field | From |
|---|---|
| `files`: `tracked`, `copied`, `copying` (status `queued`), `failed`, `removedAtSource`, `notCopied` (`baseline`), `bytesCopied`, `exact` | The `FILE#` rows |
| `openCopies` | `COPY#` rows still `running` |
| `changes`: `lastCheckedAt`, `behindSeconds` (age of the change list position), `pollIntervalMinutes`, `lastError` | `STREAM#` (`polled_at`) and the `SOURCESTATE#` errors |
| `changes.pollIntervalMinutes` | How often the change list is read now: `pollIntervalMinutes`, or `reconcileIntervalMinutes` while the connector is in webhook mode |
| `webhooks`: `mode` (`webhook` or `poll`), `expected`, `active`, `rootWatched`, `state`, `lastNotificationAt`, `lastCheckedAt`, `fallback`, `problems` | The `WEBHOOK#` row and the folders' state rows. `mode` is what the worker runs now: a connector set to webhook mode reads `poll` until its subscription is committed. `expected` counts the folders that should have a webhook (the watched ones, or a root watch's top-level folders; never the root itself), `active` those whose row names one and carries no webhook error, `problems` the folders without one (at most 10, with the code) |
| `lastFullWalkAt` | The latest `last_walk_at` of any folder, or the last scheduled full sync |
| `watchedFolders` | `SOURCE#` rows being watched |
| `copies` (first): `copied`, `waiting`, `failed`, `bytesCopied`, `lastEventAt`, `lastFullCheckAt` | The `copies` block of design A.7 that every landing worker answers: the file rows by state (`copied`, `waiting` = `queued`, `failed`), the bytes copied, the last webhook delivery and the last walk. The two times are absent until something has happened. There is no `destination` block any more |

Counts are a bounded read, not running counters. The worker reads the file rows with a projection
of `status` and `size` (eventually consistent), at most 20,000 rows, and keeps the answer in the
container for 20 seconds. Counters were not chosen because a file's state changes in five places
(walk, change list, copy function, release, facts), two functions write concurrently, and one
missed transition leaves a counter wrong until the connector is deleted. Past the cap the answer
carries `files.exact: false` and the page shows the counts as a floor. The sign-in state is not
in the answer: the connector record already carries `authorization`, and the page shows the
integration's own sign-in control.

### Web app

The connector's detail page follows what the version declares. A small registry
(`frontend/src/features/connectors/model/typePages.ts`) maps a connector type to its overview section and the wording of its
Sources tab; a type that is not listed (S3, TAMS) keeps the generic page unchanged. Nothing else
in the web app names Box.

- **Box page.** The overview keeps the health band and issues, then shows: cards for files tracked,
  copied, waiting or copying (with the open copies), failed, removed in Box, data copied, watched
  folders and files not copied; the change check (interval, last check, age of the position, last
  full scan, last error); the connector's landing bucket and the `copies` overview that every
  landing type shows; the Box account the integration signs in as, with the Reconnect action when the
  sign-in is lost; the sync (status, Sync Now with its confirmation, and a shortcut to the folders
  for a per-folder sync); and the copy failures of the latest sync that had some, with the existing
  retry. When the stats cannot be read the cards give way to an alert with Retry and the other
  panels stay. The Sources tab is "Watched folders": each folder's files are copied into the
  connector's landing bucket, and the live-source columns (state, latest media, lag, derived and analysed)
  are not shown. The detail page's quick stat reads "Folders watched / failing", and the settings
  dialogs of a folder say how its files are copied into the landing bucket (both through the same
  registry: `quickStat`, `settingsDesc` and `settingsBeforeWatchDesc` of the Sources wording).
  S3 and TAMS keep the live-source sentences.

- **Creation.** A create answers `202` and the connector is `provisioning` while a worker builds
  it, as for every type. The wizard sends one `Idempotency-Key` per open and, after a timeout or a
  5xx, reads the list for the connector before it shows a failure. The detail page then shows a
  progress panel (bar, current step, steps with done, in progress and to do marks) fed by
  `connector.provisioning` frames, with a 3 s read as the fallback; the list card shows a small bar
  and "Setting up… step N of M", or "Setup failed". Sync, Add folder, Edit, Pause and upgrade are not
  offered meanwhile (the API answers `409 CONNECTOR_PROVISIONING`).

- **Webhooks.** The overview shows a panel under the change check: how changes arrive ("Box calls
  Media Lake" or "Checked on a schedule"), and in webhook mode the webhooks in place against those
  expected (shown in red when some are missing), the time of the last notification from Box, the
  last check of the webhooks and each folder that has none with the code. A connector set to webhook
  mode that still polls (its subscription is being set up, or failed) says so. When All Files is
  watched the panel says Box allows no webhook there and the change list is read every N minutes
  instead. The generic webhook status (setting up, failed with a retry, active, repairing, not
  working) is shown under the quick stats as for any webhook-mode connector, titled "Box webhooks",
  and has no key rotation: the keys are the integration's (`webhookWords` in `frontend/src/features/connectors/model/typePages.ts`).
  The wizard and the settings dialog offer both modes from the template; a refusal for a missing key
  is shown in the reader's language beside the Box account setting
  (`CONNECTORS.INTEGRATION_CHECK.WEBHOOK_KEY_MISSING`).
- **Sign-in.** The integration picker in the create wizard shows whether an OAuth integration is
  signed in and offers Connect or Reconnect, which opens the provider's sign-in in a new tab so
  the wizard keeps its values; Check sign-in reads the state again. A connector whose record carries
  `authorization.state: lost` shows a banner on its page with Reconnect (in the same tab), and the
  health issue `integration_authorization_lost` is shown in the reader's language.
- **No target.** The catalog serves no `copyTarget` and no `targetTypes`: the wizard has no
  destination picker, because the connector copies into a bucket of its own. It serves
  `landingBucket` and `sourceStorage: {provider: "box"}` for the type.
- **Folder tree.** The add-source dialog is a tree when the worker's entries carry `parent` (or one
  is flagged `root`): the top level first, and a folder's children only when it is opened
  (`?parent=<folder id>`). An entry flagged `root` (Box's "All Files") is shown first with its own
  translated label ("All Files (whole Box account)"), as a leaf with no open button, because its
  children are the top-level folders beside it. A type whose entries carry no parent keeps the
  flat, searchable list.
- **Watch refusals.** `ROOT_WATCHED`, `ROOT_WATCH_OVERLAP`, `FOLDER_OVERLAP` and
  `TOO_MANY_FOLDERS` are shown in the dialog in the reader's language
  (`frontend/src/features/connectors/model/watchRefusal.ts`); any other refusal keeps the server's message.
- **Sync.** Sync Now and each watched folder's Sync button start the worker engine; the sync's
  view shows the reported progress, message and failed files, and none of the S3 Batch panels.
- **Delete.** The landing bucket and its copies are kept (listed as a kept resource); the
  three delete choices work on the assets because they carry the Box connector's own id; nothing
  in Box is touched. A connector of a type declaring `cleanup` may answer 409 `CLEANUP_IN_PROGRESS` while its worker
  sweeps its state: the dialog shows "Cleaning up…" and sends the same delete every 5 seconds until
  it succeeds or answers something else, and stops after 10 minutes with a message saying the
  cleanup carries on. Closing the dialog stops the resends.
- **Reconnect link.** `/workflows/integrations?integration=<id>` opens that integration's detail,
  where Connect or Reconnect is.

## Webhook mode

In `ingestMode: webhook` Box calls Media Lake when a watched folder changes, instead of the worker waiting
for its next change list check. It is the same worker and the same rules: a notification only says "look
at this item", and the worker reads the item's current state and judges it exactly as it judges an item
named by the change list. The change list is still read every `reconcileIntervalMinutes` (default 5), so a
notification that never arrives costs a delay, not a lost change.

```mermaid
flowchart LR
    box[(Box)] -- webhook per folder --> ep[Connector endpoint, box profile]
    ep --> hq[[Hooks queue]]
    hq --> w[Control worker]
    tick[Tick, every reconcileIntervalMinutes] --> w
    w -- read the item --> box
    w -- check, repair webhooks --> box
```

The diagram shows the two ways a change reaches the control worker: a Box webhook through the
connector's endpoint and hooks queue, and the tick that reads the change list and repairs the webhooks.

### What the template declares

The platform's webhook code names no connector type. The Box template declares what differs:
`capabilities: [notify, ...]`, `webhook: {profile: box, signing_keys_from: integrationId}`, and the
integration check `webhook_signing`. The effect: the endpoint is made on the webhooks service's `box`
profile and reads both signing keys from the Box integration's own secret (the integration's secret ARN,
from its resolve answer). The platform makes **no key secret** for the connector, puts no
`WEBHOOK_KEY_SECRET_ARN` in the worker's environment, never deletes a secret on a rollback or a switch back
to polling, and refuses the key rotation route with `409 WEBHOOK_KEY_ON_INTEGRATION`.

### Activation

Creating a connector in webhook mode (or switching to it) is the same flow as for any type that declares
`notify` ([Connector provisioning](provisioning.md)): the connector is created and polling, and after the
provisioning run's last write the provisioning worker requests the activation, off the request path. The
steps: the hooks queue and its dead-letter queue; the endpoint (`profile: box`, the integration's secret);
the worker's queue grants and its two variables, `HOOKS_QUEUE_URL` and `WEBHOOK_ENDPOINT_URL`; then the
worker's `webhook_activate`, which

1. checks that the endpoint refuses a request with no signature (it answers its own `401`), before Box is
   given the address;
2. writes the `WEBHOOK#` row `pending`, with `webhook_id` `connector:{connectorId}` (a Box webhook belongs to
   one folder, so the row stands for the set);
3. creates a webhook on each watched folder (for a recursive root watch: on each top-level folder; never on the root), for the 14 triggers `FILE.UPLOADED`, `COPIED`,
   `MOVED`, `RENAMED`, `TRASHED`, `DELETED`, `RESTORED` and `FOLDER.CREATED`, `RENAMED`, `MOVED`,
   `TRASHED`, `DELETED`, `RESTORED`, `COPIED`, recording each webhook's id on its folder's `SOURCESTATE#` row.

The service then enables the queue's mapping and commits the row `active`, which is what makes the worker
run in webhook mode (its `HOOKS_QUEUE_URL` is set and the row is `active`, `repairing` or `degraded`) and
moves the tick to `reconcileIntervalMinutes`. The activation spends at most 45 seconds on Box; a folder it
did not reach is created by the first safety check. When Box refuses **every** folder it tried, the
activation fails with Box's code (`WEBHOOK_REFUSED`, `WEBHOOK_CONFLICT`) and is rolled back, so the
connector keeps polling and says why; one refused folder among others only shows on that folder.

A folder that is watched later gets its webhook in `observe`, before its first walk, so a change made during
the walk is announced too. Unwatching deletes it (`release`). Deleting the connector deletes all of them
([Deleting the connector](#deleting-the-connector)), and so does switching back to `poll`
(`webhook_deactivate`, run by the service before it removes the endpoint and the queues).

A Box webhook that answers 409 (one with this target and address exists) is looked up in Box's list and
**reused if its address is this connector's** (the address is unique to the connector); its triggers are
corrected if they differ. Any other conflict fails that folder with `WEBHOOK_CONFLICT` and touches nothing.

### Notifications

The hooks queue is a FIFO queue; its messages are `{kind: "box.notification", hint: {trigger, eventId,
createdAt, sourceType, sourceId, webhookId}, ...}`
([contract](../../../contracts/webhooks/box-notification.schema.json)). For each batch the worker:

- drops, without a look-up and without a retry: a message that is not a well-formed notification; a hint
  whose `webhookId` is not one of this connector's Box webhooks (the `webhook_id` values on its state rows:
  the signing keys belong to the Box app, so the webhook id is what says whose notification it is); an event
  id the container has already looked at; a second hint about the same item in the batch; every hint while
  the connector is paused (the saved change list position is read on resume) or being deleted;
- looks up each remaining item once: a file is read from Box and judged by `files.consider` with the
  `sequence_id` of what was read, a folder starts a walk of that folder. A failed look-up is a batch item
  failure, so only that message is retried (five receives, then the dead-letter queue);
- on `WEBHOOK.DELETED` or `NO_ACTIVE_SESSION` checks the webhooks at once;
- stamps `last_delivery_at` on the `WEBHOOK#` row (the page's "last notification").

### The safety check and repair

In webhook mode every tick reads the change list (as in poll mode) and then checks the webhooks
(`box_webhooks.reconcile`). Each watched folder's webhook is read by its id (Box's list of webhooks names
only the target) and must exist, belong to that folder, call this connector's address, ask for the 14
triggers and not be disabled. Box documents no state on a webhook, so a `status` or `enabled` field that
says it is disabled is honoured when Box sends one. Repairs, in order: edit the address and triggers in
place; delete and create again; create one that is missing. A webhook of a folder that is not watched any more is
deleted. A folder that cannot be restored carries the error (`WEBHOOK_REFUSED`, `WEBHOOK_CONFLICT`) on its
state row, where connector health reads it (`source_observation_failed`), and the `WEBHOOK#` row becomes
`degraded` with the first problem in `last_error`; the next check that finds everything in place makes it
`active` again. A folder's `report_interval` is the safety check interval in this mode, so health does not
read a quiet connector as stalled.

### The root folder and webhook mode

Box forbids a webhook on folder `0`, and a folder's webhook also fires for its subfolders. So a
recursive root watch gets one webhook on each top-level folder (`box_webhooks.plan`), made, adopted,
repaired and removed by the same logic as any folder's. The worker lists the top-level folders (one
read of Box) at activation, when the root is watched (before its first walk) and at every safety
check: a top-level folder made later gets its webhook on the next check, one that is gone loses it,
and unwatching the root removes them all. Each such folder's `SOURCESTATE#` row carries
`root_child: true`, so stats count them without calling Box (`webhooks.expected` is the number of
top-level folders the connector holds or should hold, `rootWatched: true`). Files directly at the
root, and anything a webhook misses, stay on the change list, read every `reconcileIntervalMinutes`;
set it to 1 if a minute's delay matters.

Box allows 1,000 webhooks. When the root has more top-level folders than that, none is created (any
held is removed), the `WEBHOOK#` row carries `fallback: {code: "WEBHOOK_LIMIT", message, folders}`
and `stats.webhooks.fallback` shows it: changes are found by the check alone. A non-recursive root
watch has no webhooks. If Box does not list the root, the webhooks held stay and the root's state row
carries `WEBHOOK_UNAVAILABLE`. A check that runs out of time starts with the folders checked longest
ago, so every folder is reached over several checks.

The `WEBHOOK#` row's `expected` and `in_place` are rewritten whenever a folder's webhook is made or
removed (activation, a folder watched or unwatched), not only at the check.

### Pause and resume

Pausing a committed webhook-mode connector pauses its endpoint (the endpoint answers Box `503` with
`Retry-After`), turns off the tick and sends `webhook_pause`, which sets `paused` on the `WEBHOOK#` row;
queued hints are then dropped. Resuming reverses it. Box gives up on a webhook after repeated failures, so
the first safety check after a long pause recreates what Box removed.

### Rotating the webhook signing keys

Box signs every delivery with the Box app's primary and secondary signing keys, and the connector accepts
a delivery signed with either of the two keys the integration holds (the `box` and `box_secondary`
verifiers, mode `any`), so a key changes without a gap. In order:

1. In the Box developer console, on the app's webhook settings, create the new key (the console shows the
   app's two keys and lets a key be regenerated; the exact controls are Box's).
2. In Media Lake, open the Box integration and store the key that Box now holds as its **secondary** in
   `webhookSigningKeySecondary` (the old primary stays in `webhookSigningKeyPrimary`). The ingress reads
   the integration's secret again within a minute, and from then on a delivery signed with either key
   passes.
3. Let Box sign with the new key. When no delivery signed with the old key can still arrive (Box retries a
   failed delivery for a while, so wait at least an hour), store the new key in `webhookSigningKeyPrimary`
   and clear `webhookSigningKeySecondary`, or keep the next key in it for the following rotation.

At no step does a connector change, and nothing is rotated by the Connectors API: the keys are the
integration's. With neither key stored, every delivery is refused, and a connector cannot be created or
switched to webhook mode.

### Checking it works

1. Create a Box connector in webhook mode on a folder (the Box account needs a
   webhook signing key and the `manage_webhook` scope). Once the webhook is active the connector page
   shows "Box calls Media Lake" and "1 of 1" webhooks in place.
2. Upload a file into the folder in Box. The copy and the asset appear within seconds, without waiting
   for the safety check, and the page's "last notification" moves.
3. Rename the file in Box: the asset's name follows (or stays, per `onSourceRename`) and the last
   notification moves again.

## Interfaces

| Action | From | What |
|---|---|---|
| `tick` | Scheduler | Change list, first walks, scheduled full sync, facts |
| `observe`, `release` | Connectors API, on watch and unwatch | First walk; clear the first-walk mark and stop the copies of files no watched folder covers |
| `cleanup` | Connectors API, before a delete | Stop work, abort open uploads, sweep the rows; answers `{done, phase, removed, aborted, pending}` |
| `walk` | The worker itself | The next run of a walk |
| `sync`, `sync_retry` | Connectors API | The platform's sync, worker engine |
| `list_available_sources`, `check_watchable` | Connectors API | Picker, watch check |
| `stats` | Connectors API, `GET /connectors/{id}/stats` | The numbers on the connector's page; read-only |
| `asset_update_retry` | Operators, through the worker invoke | Mark again up to 200 asset updates that gave up after two days; answers `{requeued, more}` |
| `webhook_activate` | Provisioning worker, synchronously | Check the endpoint refuses an unsigned request, write the `WEBHOOK#` row `pending`, create a Box webhook per watched folder (answers `{webhookId}`) |
| `webhook_deactivate` | Provisioning worker | Delete every Box webhook of the connector; answers `{deleted, left, pending}` |
| `webhook_pause`, `webhook_resume` | Connectors API, on pause and resume | Set `paused` on the `WEBHOOK#` row |
| hooks queue batch (`Records`) | The hooks queue's event source mapping | `box.notification` hints, see [Webhook mode](#webhook-mode) |

Every answer is `{ok: true, result}` or `{ok: false, error: {status, code, message}}`.

## Errors

| Code | Meaning |
|---|---|
| `BOX_SIGN_IN_LOST` | Box refused the refreshed token, or nobody signed in; reconnect Box |
| `BOX_RATE_LIMITED`, `BOX_UNAVAILABLE` | Box limited or did not answer; the next tick tries again |
| `SOURCE_NOT_FOUND`, `SOURCE_IN_TRASH` | The folder cannot be watched |
| `ROOT_WATCHED`, `ROOT_WATCH_OVERLAP`, `FOLDER_OVERLAP`, `TOO_MANY_FOLDERS` | The Connectors API's watch rules (above) |
| `INTEGRATION_UNAVAILABLE` | The integrations service did not answer |
| `WEBHOOK_REFUSED`, `WEBHOOK_CONFLICT`, `WEBHOOK_UNAVAILABLE` | Box refused to create a folder's webhook; Box already has a webhook there that is not this connector's; Box did not answer when it was checked. Recorded on the folder's state row (health reads it) and the `WEBHOOK#` row's `last_error` |
| `WEBHOOK_WORKER_UNCONFIGURED`, `WEBHOOK_GATE_UNVERIFIED` | An activation the worker refuses: its settings are not the ones being activated; the endpoint did not refuse an unsigned request |

A failing tick is recorded on every watched folder's state row (`error`, `failure_count`), where
connector health reads it.

## Limits

- At most 100 watched folders per connector (a root watch is the only one on its integration);
  20,000 folders waiting in one walk, so a whole-account walk of a very wide account is refused.
- Box pages of 1,000 items and change pages of 500 events.
- One copy run is at most 30 minutes and stops at 25; the intake bucket aborts an unfinished
  multipart upload after a day, so a copy must finish inside it.
- Memory is about eight slices of 128 MiB, so the copy function has 3,008 MB.
- A folder rename or move walks the folder; a trashed or moved-out folder scans the file rows once
  when the connector has met the folder.

## Related

- [Connector sync](sync.md): the worker engine and its report route, including a retry that ends after the sync did.
- [Connector lifecycle](lifecycle.md): pause, resume and delete.
- [Connector provisioning](provisioning.md): the landing shape, the declared copy function and the endpoint rule.
- [Connector ingest](ingest.md): how the ingest function registers a copy.
