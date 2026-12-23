# azure-blob-connector

Media Lake's connector for Azure Blob Storage. It copies the blobs of one container into a
bucket Media Lake makes for the connector (its landing bucket) and keeps the copy in step with
Azure: new blobs, overwrites (a new version of the same asset) and deletes. It never writes to
Azure. The published S3 package, run as the connector's ingest function, registers each copy as
an asset of the Azure connector; this connector reports what only Azure knows (the blob's name,
path, modified time, whether it was removed) and the asset's Original location (the blob's name)
through the Assets service's source-facts route. The behaviour is described in
`openwiki/domains/connectors/azure-blob.md`.

The connector waits in `awaiting_setup` until the customer has deployed the ARM template in
`1.0.0/customer/` in their own subscription, typed the managed identity's client id back into
the connector's settings, and Media Lake's Check connection passes. The first steps for a person
are in `1.0.0/LIVE-CHECK.md`.

The event key (the template's hidden `eventKey` field) is made in the connector's setup panel:
press "Make a new key" and copy it. The worker's `setup_secret` action makes it (a new 64
character key in the connector's key secret, the old key kept for 24 hours) and the panel shows
it once. A stored key is never read back, so a lost key is replaced by making another. Two new
keys within a minute are refused. The endpoint keeps a key for up to a minute, so a new key may
not work for that long.

## Included

- **Settings** (`1.0.0/template.yaml`): `tenantId`, `storageAccount`, `container` (fixed after
  create), `clientId` (typed back after the deployment, not asked at create), `include`,
  `exclude`, `onSourceDelete`, `fullSyncSchedule`, `maxCopyRuns`, `dedupStrategy`. Capabilities
  `poll`, `notify`, `sync`, `cleanup`, `stats`, `setup`. Declares `landing_bucket` (ingest
  package `s3` 1.1.0), `source_storage` (provider `azure-blob`), `identity.web_identity` (the
  one audience the connector's role may ask AWS for a token for), `setup` (kind `file`, folder
  `customer/`, six values, one secret, one output) and the `azure_event_grid` webhook profile.
- **Control worker** (`src/handler.py`): `tick`, `sync` (`count` or `copy`), `sync_retry`,
  `list`, `check_setup`, `cleanup`, `stats` (with the `copies` block every landing worker
  answers), `webhook_pause`, `webhook_resume`, `asset_update_retry`, and the hints from the
  connector's hooks queue.
- **Copy function** (`src/copy_handler.py`): one blob per message through
  `shared_utilities.remote_copy`, into `LANDING_BUCKET` under the blob's own name, with the whole
  blob's MD5 checked when Azure has one and its size always.
- **Report function** (`src/report_handler.py`): finds the asset by location under the
  connector's own root and reports the blob's facts with its Original location.
- **Azure client** (`src/azure_auth.py`, `src/azure_api.py`, `src/azure_store.py`): keyless
  sign-in from the connector's AWS role (an AWS web identity token traded at Entra), and the
  Blob REST API over HTTPS with `requests`. No Azure library. Page blobs, append blobs and
  blobs in the archive tier are skipped, each with a named reason.

The logic that is not Azure's lives in the shared layer, `shared_utilities.copy_worker`, which
the Google connector uses too.

## Layout

| Path | What |
|---|---|
| `1.0.0/src/handler.py` | Entry point of the control worker |
| `1.0.0/src/copy_handler.py` | The copy function |
| `1.0.0/src/report_handler.py` | The report function |
| `1.0.0/src/azure_auth.py` | AWS web identity token, Entra exchange, token cache |
| `1.0.0/src/azure_api.py` | Blob properties, listing pages (XML), ranged reads, retries |
| `1.0.0/src/azure_store.py` | The shared worker's store for one container; `check_setup` rows; what is skipped |
| `1.0.0/src/hooks.py` | An Event Grid notice as a hint |
| `1.0.0/src/config.py` | Settings |
| `1.0.0/customer/` | The customer's ARM template (written by the template part) |
| `1.0.0/LIVE-CHECK.md` | The steps a person runs against a real Azure tenant |

## Tests

```bash
./scripts/ci/connector-suites.sh azure-blob/1.0.0
```

The tests use an in-memory Azure (`tests/world.py`: Entra's token endpoint, one container with
ETags and versions, and a fake AWS token service), moto for DynamoDB, S3 and SQS, and the real
copy engine. No Azure or AWS account is needed. What they cannot prove is listed in
`1.0.0/LIVE-CHECK.md`.
