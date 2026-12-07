# Wait for Async Job

`wait-for-async-job` · latest **1.0.0** · runs as `task_token`

> Pauses the pipeline (Step Functions .waitForTaskToken) until an external async job (e.g. a MediaConvert transcode) completes, then resumes downstream nodes with the completion result.

Pauses the pipeline (Step Functions .waitForTaskToken) until an external async job (e.g. a MediaConvert transcode) completes, then resumes downstream nodes with the completion result. Registers the job's task token in the pending-jobs table; the async-completion router resumes the execution on the completion event.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `job_handle` |  | Async job handle from an upstream submit node (carries event_source + job_id). |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `completion_result` |  | Resume payload built by the completion router: job_handle, terminal_status, output_paths, terminal_event_ref. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `timeout_seconds` | Timeout (seconds) | `number (integer)` | config | `21600` |  | Max time to wait for the async job before failing the execution. Set per pipeline for workloads that transcode long/high-res sources. |
| `heartbeat_seconds` | Heartbeat (seconds) | `number (integer)` | config |  |  | Optional Step Functions task heartbeat window. Leave unset for long jobs: Timeout (seconds) already bounds the wait, and the stale-job sweeper already fails jobs past their deadline. Setting this adds a second, shorter deadline that overrides Timeout — a job is killed if no heartbeat lands inside the window. Heartbeats come from the sweeper on a 15-minute schedule, so values below 1800 will kill healthy long-running jobs. |
| `dry_run` | Dry Run | `boolean` | config | `false` |  | Validate the job_handle structure without registering a real wait. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Pauses the pipeline (Step Functions .waitForTaskToken) until an external |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
