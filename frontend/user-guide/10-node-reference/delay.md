# Delay

`delay` · latest **1.0.0** · runs as `lambda`

> Pauses the run for a number of seconds (1-900), or until a date and time that is fixed or comes from an earlier step. Compiles to native Step Functions states; no Lambda runs.

Deterministic pause compiled to a native Step Functions Wait state (1-900 seconds). No Lambda runs during the wait — the state machine itself idles, making playback scrubbing and time-compression testable with known gaps.

### Waiting until a time from another step

Set **Until** to one reference, `{{nodes.<step>.output.<path>}}`, whose value is an RFC 3339
timestamp (`2027-01-15T09:00:00Z`). The step must run before the Delay, or be the trigger
(`{{nodes.<trigger>.output.params.publish_at}}`). Indexes count from 0 (`slots[0].start`);
counting from the end and `?? default` are not supported here.

The path is read exactly as the step wrote it: a trigger's output is camelCase
(`assetId`), unlike `{{…}}` in a node's settings, which also answers the snake_case
spelling. The value is checked when the run gets there; one that is missing or not a
timestamp fails the run. The step's whole output is read, so it must be under 256 KB; for
a large output, add a Transform that picks out the time and reference that.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `input` |  | Passed through unchanged after the wait |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `output` |  | The upstream payload, untouched |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `flow_type` | Flow Type | `select` | config | `wait` |  | Compiles to a native Step Functions Wait state. |
| `mode` | Wait | `select` | config | `duration` |  | Wait for a number of seconds, or until a date and time. |
| `seconds` | Seconds | `number (integer)` | config | `10` |  | How long the workflow waits. |
| `until` | Until | `text` | config |  |  | The date and time to wait until: a fixed RFC 3339 value with a time zone (2027-01-15T09:00:00Z), or one reference to an earlier step's output, {{nodes.<step>.output.<path>}}, whose value is RFC 3339. A fixed time is at most a year after the pipeline is saved; a referenced one is checked when the run gets there. A time already past continues at once. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Pauses the run for a number of seconds (1-900), or until a date and time that |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
