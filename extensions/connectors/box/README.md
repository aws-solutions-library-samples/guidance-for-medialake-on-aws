# box-connector

Media Lake's connector for Box. It copies the files of chosen Box folders into an S3 connector's
bucket and keeps the copy in step with Box: new files, new versions, renames, moves and
deletes. It never writes to Box. The S3 connector on the bucket registers each copy as an asset;
this connector reports what only Box knows (name, path, owner, dates, removed) through the Assets
service's source-facts route. The behaviour is described in
`openwiki/domains/connectors/box.md`.

## Included

- **Settings** (`template.yaml`): `integrationId` (a Box integration), `destinationConnectorId` and
  `destinationPrefix` (the copy target, fixed at create), `ingestMode`, `pollIntervalMinutes`,
  `reconcileIntervalMinutes`, `include`, `exclude`, `onSourceDelete`, `onSourceRename`,
  `fullSyncSchedule`, `maxCopyRuns`, `boxCallsPerMinute`, `deepVerify`. Per watched folder:
  `importExisting` and `recursive`. Capabilities `poll`, `browse`, `sources`, `sync`.
- **Control worker** (`src/handler.py`): `tick`, `observe`, `release`, `walk`, `sync`,
  `sync_retry`, `list_available_sources`, `check_watchable`.
- **Copy function** (`src/copy_handler.py`): one file per message through
  `shared_utilities.remote_copy` with `BoxByteSource`.
- **Box client** (`src/box_api.py`, `box_source.py`, `box_urls.py`, `box_signature.py`,
  `box_errors.py`).

## Layout

| Path | What |
|---|---|
| `src/handler.py` | Entry point, action dispatch, tick, observe, sync |
| `src/copy_handler.py` | The copy function |
| `src/files.py` | The one rule for what to do about a file |
| `src/walker.py` | Resumable folder walk |
| `src/changes.py` | Change list, event snapshots, folder events |
| `src/facts.py` | Source facts reported to assets |
| `src/hooks.py` | Webhook hints (not fed by the platform yet) |
| `src/catalog.py` | Folder picker and watch check |
| `src/state.py`, `src/syncjob.py`, `src/scope.py`, `src/config.py` | Rows, sync counters, paths and names, settings |
| `src/platform_api.py` | Signed platform calls and the Box token |

## Tests

```bash
./scripts/ci/connector-suites.sh box/1.0.0
```

The tests use an in-memory Box (`tests/world.py`), moto for DynamoDB and S3, and the real copy
engine. No Box account is needed.
