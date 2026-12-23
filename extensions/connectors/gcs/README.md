# gcs-connector

Media Lake's connector for Google Cloud Storage. It copies the objects of one bucket into a
bucket Media Lake makes for the connector (its landing bucket) and keeps the copy in step with
Google: new objects, overwrites (a new version of the same asset) and deletes. It never writes
to Google. The published S3 package, run as the connector's ingest function, registers each
copy as an asset of the Google connector; this connector reports what only Google knows (the
object's name, path, modified time, whether it was removed) and the asset's Original location
(the object's name) through the Assets service's source-facts route. The behaviour is described
in `openwiki/domains/connectors/gcs.md`.

The connector waits in `awaiting_setup` until the customer has deployed the Terraform in
`1.0.0/customer/` in their own Google project and Media Lake's Check connection passes. The
first steps for a person are in `1.0.0/LIVE-CHECK.md`.

## Included

- **Settings** (`1.0.0/template.yaml`): `projectId`, `projectNumber`, `sourceBucket` (fixed after
  create), `include`, `exclude`, `onSourceDelete`, `fullSyncSchedule`, `maxCopyRuns`,
  `dedupStrategy`. Capabilities `poll`, `notify`, `sync`, `cleanup`, `stats`, `setup`. Declares
  `landing_bucket` (ingest package `s3` 1.1.0), `source_storage` (provider `gcs`), `setup`
  (kind `git`, folder `customer/`, one packed value `medialake_setup`) and the `gcs_pubsub`
  webhook profile.
- **Control worker** (`src/handler.py`): `tick`, `sync` (`count` or `copy`), `sync_retry`,
  `list`, `check_setup`, `cleanup`, `stats` (with the `copies` block every landing worker
  answers), `webhook_pause`, `webhook_resume`, `asset_update_retry`, and the hints from the
  connector's hooks queue.
- **Copy function** (`src/copy_handler.py`): one object per message through
  `shared_utilities.remote_copy`, into `LANDING_BUCKET` under the object's own name, with the
  whole object's CRC32C checked at any size.
- **Report function** (`src/report_handler.py`): finds the asset by location under the
  connector's own root and reports the object's facts with its Original location.
- **Google client** (`src/gcs_auth.py`, `src/gcs_api.py`, `src/gcs_store.py`): keyless sign-in
  from the connector's AWS role through Google's token service, and the Cloud Storage JSON API
  over HTTPS with `requests`. No Google library.

The logic that is not Google's lives in the shared layer, `shared_utilities.copy_worker` (the
rows, the one rule for an object, the listing, the copy and report functions, cleanup, stats,
the setup check, hints and the signed platform client), so the Azure connector is a thin
adapter too.

## Layout

| Path | What |
|---|---|
| `1.0.0/src/handler.py` | Entry point of the control worker |
| `1.0.0/src/copy_handler.py` | The copy function |
| `1.0.0/src/report_handler.py` | The report function |
| `1.0.0/src/gcs_auth.py` | Signed AWS request, token exchange, token cache |
| `1.0.0/src/gcs_api.py` | Object facts, listing pages, ranged reads, retries |
| `1.0.0/src/gcs_store.py` | The shared worker's store for one bucket; `check_setup` rows |
| `1.0.0/src/hooks.py` | A Pub/Sub notice as a hint |
| `1.0.0/src/config.py` | Settings |
| `1.0.0/customer/` | The customer's Terraform (written by the template part) |
| `1.0.0/LIVE-CHECK.md` | The steps a person runs against a real Google project |

## Tests

```bash
./scripts/ci/connector-suites.sh gcs/1.0.0
```

The tests use an in-memory Google (`tests/world.py`: the token service, one bucket with
generations), moto for DynamoDB, S3 and SQS, and the real copy engine. No Google account is
needed. What they cannot prove is listed in `1.0.0/LIVE-CHECK.md`.
