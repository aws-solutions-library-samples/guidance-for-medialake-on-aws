# Wait for Ingest

`wait-for-ingest` · latest **1.0.0** · runs as `task_token`

> Pauses the run until the subject asset's upload has fully landed, then passes the upstream data through. Resumes at once if already complete; fails if the upload is aborted.

Pauses the run until the subject asset's upload has fully landed, then passes the
upstream data through unchanged, plus an `ingest` block.

Use it in a run started by **Object Ingest Started** (connector-ingest-trigger 1.1.0):
steps before it run on the first part of a multipart upload (for example Source Media
Info 1.1.0 on the partial object); steps after it see the complete object.

### When it resumes

| Asset state when the step runs | What happens |
|---|---|
| Complete (an ordinary upload, or the upload already finished) | Resumes at once; `ingest.waited` is `false`. |
| `receiving` (upload in progress) | Pauses until the connector publishes **Object Ingest Completed**, then resumes; `ingest.waited` is `true`. |
| Aborted or deleted | Fails the step. A run already paused fails when the connector publishes **Object Ingest Aborted**. |
| Asset Service unreadable | Pauses; the completion event or the timeout decides. |

Every run paused on the same asset resumes from the one completion event.

### Output

The upstream data, unchanged, plus:

```json
{"ingest": {"status": "completed", "asset_id": "…", "waited": true,
            "upload_id": "…", "completed_at": "<ISO 8601>"}}
```

It is not a job handle, so a following **MediaConvert Submit** takes its submit leg.

### Gotchas

- **Timeout (seconds)** bounds the wait (default six hours). Size it to the slowest
  upload you expect; a run past it fails.
- The step never retries: a retry would wait on a new task token that the registered
  wait does not hold.
- The asset is the run's subject unless **Asset ID** names another, or the upstream data
  carries `asset_id`. A run with several subjects is refused.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `upstream` |  | Any upstream output (e.g. media info on the partial object). Passed through unchanged once the upload is complete. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `ingested` |  | The upstream data, unchanged, plus an ingest block recording the completed upload. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `timeout_seconds` | Timeout (seconds) | `number (integer)` | config | `21600` |  | Longest time to wait for the upload to complete before failing the run. Size it to the slowest upload you expect. |
| `asset_id` | Asset ID | `text` | config | `` |  | Asset to wait for. Leave blank to wait for the run's subject asset. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Pauses the run until the subject asset's upload has fully landed, then passes |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
