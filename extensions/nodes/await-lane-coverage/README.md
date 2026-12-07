# Await Lane Coverage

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
