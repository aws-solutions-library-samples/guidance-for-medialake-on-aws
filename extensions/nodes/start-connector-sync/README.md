# Start Connector Sync

Starts a sync of one connector, or of one of its watched sources, from a pipeline. The node
only starts the sync. It does not wait for it and does not read its result.

The node calls `POST /connectors/{id}/sync` (or `/connectors/{id}/sources/{ref}/sync` with
`source_ref`) **as the `pipeline-node` service identity**. That identity needs
`connectors:sync`.

## Settings

| Setting | Meaning |
|---|---|
| `connector_id` | The connector to sync. Required. |
| `mode` | `copy` ingests what the connector finds. `count` only lists it. Required, no default. |
| `source_ref` | Sync one watched source instead of the whole connector. Optional. |
| `dry_run` | Check the run's origin and report what would start. Sends nothing. |

A `count` sync is refused with `SyncModeInvalid` by a connector on the batch engine. The step
fails with the route's message. Use a worker-engine connector, or `copy`.

## Outputs

Every output carries `sync`: `{outcome, sync_id, connector_id, mode}`. Exactly one output
runs per step.

| Output | `sync.outcome` | When |
|---|---|---|
| `sync` | `started` | The route accepted the sync. `sync_id` is the new sync. |
| `sync` | `dry_run` | `dry_run` is on and nothing was sent. |
| `already_running` | `already_running` | The connector was already syncing (409 `CONNECTOR_SYNC_RUNNING`). The step succeeds, nothing new started, `sync_id` is empty. |
| `refused` | `SELF_SYNC` | See below. Nothing was sent. |
| `failure` | | Any other refusal: `CONNECTOR_AWAITING_SETUP`, `SyncModeInvalid`, a denial. |

An output with no step wired to it ends the run successfully.

## Loops

A `copy` sync ingests files, and each ingest can start a pipeline listening on that
connector. Two guards cover this:

- **Deploy lint.** A pipeline with a `connector-ingest-trigger` (or an ingest
  `connector-event-trigger`) on connector X and a `start-connector-sync` of X with
  `mode: copy` is refused (`PIPE_SELF_LOOP`). The lint reads the keys `connector_id` and
  `mode`. A templated `connector_id` is skipped, and a `count` sync is not a loop.
- **`SELF_SYNC` at run time.** When the run was started by an ingest of the same connector,
  the node sends nothing and answers `SELF_SYNC` on `refused`. This covers a templated id
  the lint could not check.

`SELF_SYNC` only sees runs started by a connector ingest (origin kind `connector`). A run
started through `service-event-trigger` or `invoke-pipeline` has another origin and gets no
`SELF_SYNC` protection. Only the S3 connector was checked to set that origin; other connector
types may not. A loop through two pipelines and two connectors (a pipeline on X syncing Y, a
pipeline on Y syncing X) is caught by neither guard.

## Retries

The node retries only a failed call. A retried step that finds the first attempt's sync still
running gets `already_running`, not a second sync.
