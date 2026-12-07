# Submit Alignment Window

`align-window-submit` · latest **1.0.0** · runs as `task_token`

> Submits ONE planned alignment batch as an async wav2vec2 forced-alignment job and parks the Map iteration on a Step Functions task token until the job's completion event resumes it.

Submits ONE planned alignment batch as an async wav2vec2 forced-alignment job and parks the Map iteration on a Step Functions task token until the job's completion event resumes it.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `batch` |  | A map-items chunk of exactly ONE planned batch from align-window-plan (chunk_size 1). One iteration holds one task token, so it can wait on exactly one job. The audio is NOT read from here — configure audioUri. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `job_handle` |  | event_source + job_id of the queued alignment job, the batch's index/start/end, and metadata (model, audio_uri, span_count, transcript digest). align-window-collect reads job_id off it and fetches the result. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `audioUri` | Audio (s3:// URI) | `text` | config |  |  | The 16 kHz mono WAV the transcript was produced from, normally audio-normalize's asr_derivative. Required: a Map iteration's input is its planned batch and carries no audio. It must be the SAME audio the transcript came from, because alignment against different audio returns wrong timings rather than an error. |
| `timeout_seconds` | Wait budget (seconds) | `number` | config | `10800` |  | How long this batch's iteration may stay parked on its job before Step Functions fails it. No Lambda runs while the job waits in the Models Service queue, so this is sized for the backlog, not the alignment. |
| `transientRetries` | Resubmits on an infrastructure failure | `number` | config | `1` |  | When Step Functions retries this iteration after its job failed, the Models Service's idempotency key hands back the SAME failed job. If it failed for an INFRASTRUCTURE reason (a signature skew, a throttle, a lost worker) it is resubmitted under a fresh key, up to this many times. Failures about the work itself are never resubmitted. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Submits ONE planned alignment batch as an async wav2vec2 forced-alignment job |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
