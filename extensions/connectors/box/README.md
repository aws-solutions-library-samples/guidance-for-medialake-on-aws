# box-connector

Media Lake's connector for Box. It copies the files of chosen Box folders into a bucket Media
Lake makes for each Box connector (its landing bucket) and keeps the copy in step with Box: new
files, new versions, renames, moves and deletes. It never writes to Box. The published S3
package, run as the connector's ingest function, registers each copy as an asset of the Box
connector; this connector reports what only Box knows (name, path, owner, dates, removed) and
the asset's Original location (`files/{fileId}`) through the Assets service's source-facts
route. The behaviour is described in `openwiki/domains/connectors/box.md`.

Version 2.0.0 is a breaking change from 1.0.0: the copy target (`destinationConnectorId`,
`destinationPrefix`) is gone. A Box connector of 1.0.0 is deleted and created again.

## Included

- **Settings** (`template.yaml`): `integrationId` (a Box integration), `ingestMode`,
  `pollIntervalMinutes`, `reconcileIntervalMinutes`, `include`, `exclude`, `onSourceDelete`,
  `onSourceRename`, `fullSyncSchedule`, `maxCopyRuns`, `boxCallsPerMinute`, `deepVerify`. Per
  watched folder: `importExisting` and `recursive`. Capabilities `poll`, `browse`, `sources`,
  `sync`, `cleanup`, `stats`, `notify`. Declares `landing_bucket` (ingest package `s3` 1.1.0)
  and `source_storage` (provider `box`); no `setup`, so its endpoint follows `ingestMode`.
- **Control worker** (`src/handler.py`): `tick`, `observe`, `release`, `walk`, `sync`,
  `sync_retry`, `list_available_sources`, `check_watchable`, `cleanup`, `stats` (with the
  `copies` block every landing worker answers), the webhook actions.
- **Copy function** (`src/copy_handler.py`): one file per message through
  `shared_utilities.remote_copy` with `BoxByteSource`, into `LANDING_BUCKET` under
  `{fileId}/{name}`.
- **Report function** (`src/report_handler.py`): finds the asset by location under the
  connector's own root and reports the file's facts with its Original location.
- **Box client** (`src/box_api.py`, `box_source.py`, `box_urls.py`, `box_signature.py`,
  `box_errors.py`).

## Layout

| Path | What |
|---|---|
| `src/handler.py` | Entry point, action dispatch, tick, observe, sync |
| `src/copy_handler.py` | The copy function |
| `src/report_handler.py` | The report function |
| `src/files.py` | The one rule for what to do about a file |
| `src/walker.py` | Resumable folder walk |
| `src/changes.py` | Change list, event snapshots, folder events |
| `src/facts.py` | Source facts and the Original location reported to assets |
| `src/hooks.py` | Webhook hints |
| `src/catalog.py` | Folder picker and watch check |
| `src/state.py`, `src/syncjob.py`, `src/scope.py`, `src/config.py` | Rows, sync counters, paths and names, settings |
| `src/platform_api.py` | Signed platform calls and the Box token |

## Tests

```bash
./scripts/ci/connector-suites.sh box/2.0.0
```

The tests use an in-memory Box (`tests/world.py`), moto for DynamoDB and S3, and the real copy
engine. No Box account is needed.
