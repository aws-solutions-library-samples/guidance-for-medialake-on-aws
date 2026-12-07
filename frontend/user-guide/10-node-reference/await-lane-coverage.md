# Await Lane Coverage

`await-lane-coverage` · latest **1.0.0** · runs as `lambda`

> Waits, bounded, until a segment lane of an asset reaches a target (the timeline's end, or an explicit target in ms), checking on an interval, then proceeds; or proceeds or fails at the limit.

Waits, bounded, until one segment lane of an asset covers the asset's end, then lets the
run continue. Built for the hour pipeline on live sources: the hour closes when the
source's head passes its end, but Media Lake's own transcript of the last window lands a
Transcribe job later, and no event can resume a running pipeline when a lane moves. The
node checks the lane every `pollSeconds` and proceeds the moment it is covered.

- **Target.** `(endNs − startNs) / 10^6` from the trigger's timeline bounds
  (`{{nodes.<trigger>.output.params.start}}` / `.end` on `AssetMediaTimelineChanged`):
  the asset's end in ms from its timeline start, the unit lane ranges use.
- **Head.** The largest committed `range.toMs` in the lane's history
  (`GET /v1/assets/{id}/segments/versions` through `AssetAccessor.list_segment_versions`,
  window appends and edits, every page).
  Each committed write moves the lane's head to its range's end and never back; pending
  and rejected versions are left out. Ready when `head ≥ target − toleranceMs`
  (default 1,000).
- **Explicit target (1.1.0).** `targetMs` replaces the timeline bounds with a target
  in ms; `0` is ready at once with no lane read. The live-hour incremental pipeline uses
  it so a window-commit run passes straight through and a finalize run waits for the
  hour's end.
- **Bounded.** `maxWaitSeconds` (default 600, 0–840, inside the 900 s Lambda limit).
  At the limit, `onTimeout: proceed` (default) outputs `ready: false` with a warning and
  the run reads the lane as it is; `fail` fails the step.
- A lane the asset does not have yet (404) is "not ready". Any other non-200 is
  transient and retried.

Output: `ready`, `waited_seconds`, `head_ms`, `target_ms`, `checks`.

A processed window with no speech still moves the head: the Asset Service records an
empty slice write at or past the head as an empty append with the window's range. So a
silent last window counts as covered, and the limit is the backstop for a window that is
never processed.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `upstream_result` |  | Usually the trigger that announced the asset's timeline complete. Supplies asset_id when 'assetId' is not configured (asset_id, then params.asset_id). |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `coverage` |  | Whether the lane covered the asset's end, and how long the wait was. |
| `failure` |  | Emitted on a configuration error, a lane read that keeps failing, or the limit with 'onTimeout: fail'. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `assetId` | Asset ID | `text` | config | `` |  | The asset whose lane is checked. If blank, falls back to the upstream output's asset_id, then params.asset_id. |
| `namespace` | Lane | `text` | config | `audio.transcript` |  | The segment lane that must cover the asset. |
| `startNs` | Timeline Start (ns) | `text` | config | `` |  | The asset's timeline start in nanoseconds, as a decimal string, normally {{nodes.<trigger>.output.params.start}} from AssetMediaTimelineChanged. |
| `endNs` | Timeline End (ns) | `text` | config | `` |  | The asset's timeline end in nanoseconds, as a decimal string, normally {{nodes.<trigger>.output.params.end}}. |
| `targetMs` | Target (ms) | `text` | config | `` |  | Overrides the timeline bounds: how far, in ms from the timeline start, the lane must reach. 0 is ready at once with no lane read. Blank uses Timeline Start and End. |
| `toleranceMs` | Tolerance (ms) | `number (integer)` | config | `1000` |  | Ready when the lane's head is at most this far short of the asset's end. |
| `pollSeconds` | Check Every (seconds) | `number` | config | `20` |  | Seconds between lane checks. |
| `maxWaitSeconds` | Maximum Wait (seconds) | `number` | config | `600` |  | Longest wait before 'onTimeout' applies. 0 checks once. At most 840, inside the node's 900 s Lambda limit. |
| `onTimeout` | At The Limit | `select` | config | `proceed` |  | 'Proceed' outputs ready: false and the run continues with the lane as it is; 'Fail' fails the step. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Waits, bounded, until a segment lane of an asset reaches a target (the |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
