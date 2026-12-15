# Live Hour Advance Prepare

The first and the third step of `live-hour-interviews-incremental`, which analyses a live
hour once per transcript commit instead of once when the hour ends. It keeps the hour's
progress in the pipeline's state, grouped by the derived hour asset.

- **`mode: classify`** (right after the triggers). Tells a window commit
  (`AssetMetadataUpdated` on the transcript lane), the hour's completion
  (`AssetMediaTimelineChanged`, `complete`) and an explicit start apart by the run's
  `origin.kind`, then the detail-type in `origin.triggeredBy`. An explicit start is a
  window commit, or the completion when the hour's liveness is already `complete`.
  Routes `skip` when the asset is not a derived live hour, is gone, is already `final`,
  or a window commit brought nothing past `processed_until_ms`. On `go` it outputs
  `target_ms` for `await-lane-coverage` (0 for a window commit, the hour's end for the
  completion). It is the only step that creates the `hour` document: on first sight it
  adds the hour to its source's `open-hours` index bucket (`_index-0` … `_index-7`, by
  the first byte of SHA-256 of the source asset id) and only then creates `hour` with
  `expected_revision=0` and `indexed: true`, so the index never misses an hour that
  exists. An `hour` without `indexed` is repaired. A schedule start routes `skip`.
- **`mode: prepare`** (after the coverage wait). Reads `hour` again and the hour's
  transcript lane by range from the hour's start, numbering each window's speakers as
  the whole-hour export does (`w03_spk_1`). Outputs the analysed range
  `[processed_until_ms, head_ms)`; the tail from the oldest open segment (else the last
  settled one); the live prompt's slots (`transcript` with an `id` per cue and
  `hh:mm:ss.sss` times, `settled_segments`, `hour_speakers`); the tail as flat rows for
  `extract-lower-third-frames`; the stored frame readings older than the range for
  `merge-onscreen-names`; the pending outbox actions; and `finalize`, true when the
  completion was seen and the lane reached the hour's end (or the coverage wait timed
  out). A stretch with no new cue routes `skip`. An hour with no speech at its end is
  committed `final` and leaves the index here.

**Out-of-order windows.** The live transcript pipeline runs windows concurrently, so
window N+1 can commit before window N. Both modes therefore use the lane's **contiguous
head**: the end of the gap-free committed prefix of its history from the hour's start
(appends and edits, since a window committing behind the lane's head is recorded as an
edit; gaps up to `gapToleranceMs`, default 2000, are joined). A commit past a gap routes
`skip nothing_new`, and N's own commit later carries both windows. Rows are read only up
to that head, so window labels are numbered over a prefix and never shift. The finalize
run is decided on the latest committed end and reads the whole lane: a gap still open
then belongs to a window that was silent (it writes no version) or arrives after the hour.

State: pipeline slots `hour` and `open_hours` (read and write) and `readings` (read).
The pipeline needs `settings.state` with the pipeline scope and
`groupKey: "{{trigger.subject.assetId}}"`.

## 1.1.0 — the finalize backstop

The hour's completion is the last event an hour receives. If its run is lost (single
flight expiring, a trigger dead letter, an event never delivered), nothing else would
finalize the hour. 1.1.0 adds the backstop.

- **Sweep.** A schedule start (the pipeline's hourly `finalize_sweep`, groupless) reads
  the eight `open-hours` index buckets, never every hour group. Entries older than
  5,700 s (one hour plus the 2,100 s single-flight hold budget) are candidates; for those
  only it reads `hour` (`group=` the hour) and the asset. It selects the hours not `final`
  whose liveness is `complete` and whose `hour` was last written more than 2,100 s ago, or
  `stalled` and last written more than `stallCloseSeconds` ago (default 7,200), and routes
  **`sweep`** with them in `stale` (`[{assetId}]`, oldest first, at most 500; a WARNING
  when more qualify) for `requeue-self`. None: `skip no_stale_hour`. An entry whose
  `hour` is final or gone, or whose asset answers 404, is removed; that is the only
  state the sweep writes. An hour at 6 `finalize_attempts` is not selected again: it is
  listed in `abandoned`, logged at ERROR and counted `LiveHourFinalizeAbandoned`.
  `LiveHourFinalizeRedriven` counts the re-driven hours.
- **Attempts.** A completion, or an explicit start on a `complete` or `stalled` hour,
  increments `finalize_attempts` in the same `update` before any work, so a run that
  fails later still counts. Window commits never count.
- **Forced close.** With 3 attempts already counted, the run routes **`close`** with
  `closed_reason: finalize_failed`. An explicit start on a `stalled` hour quiet longer
  than `stallCloseSeconds` routes `close` with `closed_reason: stalled`; a younger one
  routes `skip stalled_recent`. The request is recorded as `hour.closing`, which the
  reconcile step reads to run its model-free close; a `go` clears it.
- **Silent hour.** `prepare` no longer commits an hour without speech `final` itself; it
  records `closing: complete` and routes `close`, so the hour is acknowledged, leaves the
  index and is sealed by the same steps as every other hour.

`LiveHourFinalizeRedriven`, `LiveHourFinalizeAbandoned` and `LiveHourLateWindow` are EMF
lines in `MediaLake/Nodes`; the first two carry the dimension `Deployment`
(`{prefix}-{env}`), on which the pipelines service stack alarms.

## 1.2.0 — failure injection

The fault-injection stage of the live-hour rollout proves the pipeline converges after the failures it is
built to survive. A new `faultInjection` setting (pipeline variable
`live_hour_fault_injection`) is off when empty; each entry is
`{"point": …, "hourAssetId": …, "times": N}` and names the one hour asset it disturbs;
`sourceAssetId` instead of `hourAssetId` disturbs every hour of that live source, for a point
that must fire on an hour not created yet (`kill_after_index`). The
same list is wired into every step that hosts a point; each acts on its own points and
checks the rest, so a misspelt point fails the run instead of testing nothing.

- **`drop_hour_complete`** (classify): that hour's completion event routes
  `skip fault_drop_hour_complete` and writes nothing, as if it had been lost. The sweep's
  re-drive (a spawned start) is not dropped, so the hour is finalized end to end by the
  sweep and `requeue-self`.
- **`kill_after_index`** (classify): the run fails with a permanent error after the
  `open-hours` index write and before the `hour` create, `times` times per hour
  (default 1, at most 10). The count is kept in the pipeline-scope `faults` slot of the
  hour's group and committed before the error, so the next run passes.
- **`fail_finalize`** (prepare): every finalize run of that hour fails. classify counts
  each attempt first, so the fourth start routes `close` with
  `closed_reason: finalize_failed` and never reaches prepare.

State: 1.2.0 adds the pipeline slot `faults` (read and write).
## 1.3.0 — live stories The stories themselves are decided by
[Reconcile Live Partition](../reconcile-live-partition/README.md) 1.5.0.

- **classify** records `origin_ns` on a new `hour` document: the hour's start on the
  source's timeline (`derivation.range.start`, else `mediaTimeline.start`), so stories can
  compare times across hours. An hour created before 1.3.0 has none and takes no story
  parts.
- **The `stories` route.** An explicit start whose subject is not a derived live hour is
  the sweep's re-drive of a live source. When the run's `stories` document (its group is
  that source) holds an open story or a pending story action, classify routes the new
  `stories` output with `stories_close: true`, `source_asset_id` and `hour_asset_id: null`;
  otherwise it skips `not_a_live_hour` as before.
- **prepare** outputs `open_stories` (JSON) for the partition prompt's slot: up to 8 open
  stories of the source (`stories`, group = the source asset id) whose nearest part is
  within `storyMaxGapSeconds` (default 1,200) of the tail's start, newest first, each
  `{story_key, title, summary, key_people, key_organizations, key_locations,
  minutes_before_this_transcript}`. It is `[]` when `liveStories` is false, the hour has no
  `origin_ns`, or the source has no stories document. `settled_segments` entries carry
  their `story_key`.
- **The sweep** reads the eight `open-story-sources` buckets after the open-hours ones. A
  source that no open hour names is re-driven (`{assetId}` in `stale`, after the hours,
  under the shared cap of 500) when an open story has been idle for `storyIdleSeconds`
  (default 1,800) of wall time, or its pending story actions have been untouched for 900 s.
  An open hour that the sweep removes or abandons does not name its source: it is never
  re-driven again, so it must not keep the source's stories open.
  An entry whose stories document is gone is removed. The selection ignores `liveStories`,
  so stories still close when it is switched off. `LiveHourFinalizeRedriven` still counts
  hours only; `LiveStorySourcesRedriven` counts the sources.

State: 1.3.0 adds the pipeline slots `stories` (read) and `open_story_sources` (read and
write).

## 1.4.0 — the post-close run and the story look-back (feature)

The finalize sweep lists the closed hours of the open-hours index's `post_close` map
(written by reconcile-live-partition 1.7.0) as `{assetId, post_close: true,
source_asset_id}` and drops entries older than six hours with a warning. `classify` in
the spawned run routes `post_close` with `hour_asset_id` and `source_asset_id`: wire the
faces seal and reconcile-live-partition's `post_close` step there. `open_stories` also
offers the source's open stories that ended within `storyMaxGapSeconds` before the
hour's start while the tail starts within `storyMaxGapSeconds` of it.

## 1.5.0 — the apply sweep and the apply run (feature)

- A schedule start whose params carry `sweep: apply` (the template's per-minute
  `apply_sweep`) lists the open hours whose own outbox, or whose source's `stories`
  outbox, holds pending actions, as `{assetId, apply: true, source_asset_id,
  group: "{hour}#apply"}`, and routes `sweep`. A finalizing hour is left to its close run.
- A spawned start whose params carry `apply: true` routes the new outcome `apply` with
  `hour_asset_id` and `source_asset_id`.
- Every re-drive item names its state `group` (the hour; the source for a stories-only
  run), which the template's `groupKeyByOrigin.spawned: "{{trigger.params.group}}"` reads.

## 1.6.0 — a bounded partition tail (feature)

- `prepare` takes `maxTailSeconds` (0, the default, reads the whole tail as 1.5.0 does).
  A tail whose oldest open segment is long is cut at `tail_cut_ms`: the first cue at or
  after the newest cue minus the bound, never past the analysed range's start, never
  within 120 s of the segment's stored end, and at least 120 s after its start.
- The cut-off part of that segment is the last `settled_segments` entry (its start, the
  cut, kind, subject and participants, no story), so the prompt reads the cut tail as the
  segment carrying on. `transcript`, `segments`, `cue_count` and the chunk times follow
  the cut; `tail_start_ms` is still the segment's start.
- Give `tail_cut_ms` to [Reconcile Live Partition](../reconcile-live-partition/README.md)
  1.7.3's `tailCutMs`, which joins the partition's first part back to the segment.

## 1.7.0 — a window route (feature)

- `classify` takes `windowRoute` (blank, the default, routes `go` as 1.6.0 does). Set to
  `window`, a window run (`case: window`, coverage target 0) takes the new `window`
  output, and `route` in its output is `window`.
- A window run has nothing to wait for, so wire `window` straight to the `prepare` step and
  keep `go` on the coverage step that only an hour's completion needs. That skips one
  step, about a second, on every window run. `prepare` then reads no coverage output:
  give it `coverageReady: {{nodes.coverage.output.ready ?? null}}`.
