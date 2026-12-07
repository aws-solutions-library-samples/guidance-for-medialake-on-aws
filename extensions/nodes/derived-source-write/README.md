# Derived Source Write

After **Live Source Timeline** on the Default TAMS Pipeline, for every derived asset with
write-back (the connector's `createDerivedAssetSources`; from 1.0.1 of Live Source Timeline,
every range that ends after the source's `writeSince`): it creates the asset's own Source and Flows in the store
(UUIDv5 ids, `medialake.*` tags), registers the origin's segments over the range on them
by reference (no media copied, at most 4 posts of 25 segments per Flow a run, resumed from
each Flow's latest segment) and closes them once the range is closed and covered. The
first creation publishes `TamsDerivedSourceCreated`.

It uses the connector's **write integration**, which must reach the read integration's
store with read, write and delete and without admin (`WRITE_INTEGRATION_INVALID`
otherwise).

## Append in batches of (segments)

`appendBatchSegments`, 1 to 25, default 1. At 1 every run appends, so the derived Source
stays at the live edge. At N the node appends only when the range opens, when it closes,
or when the head has crossed an N-segment boundary since the stored head; a run that is
not due makes no store request and no credential resolve and outputs
`skipped: batching`. Nothing is stored for it: the next due run appends everything
waiting. The maximum keeps a due run within one run's 100 segments per Flow, so the closing
run (always due) covers the range in one run.

## Recovered ranges (1.0.1 to 1.0.3)

Live Source Timeline 1.0.1 and later pass on, at most one a run, a closed range whose own
Source is not attached: one an outage left short of its end, or one never written. 1.0.2
writes such an item after every live item, with up to 8 posts of 25 segments in the run
instead of 4 (about 70 s on a store that takes 8-9 s a POST). A failure on it does not
fail the run:

- A transient failure (the store or the platform did not answer) is output as `deferred`.
  Each later recovery check that finds the range resumes from each Flow's latest segment
  until it is covered, closed and handed to **Derived Source Attach** (an hour of 7 s
  segments on a video and an audio Flow takes about 6 runs).
- A permanent fault (a refusal, a malformed range, an unusable write integration) is
  output as `failed` with its `reason` (1.0.3; 1.0.2 reported it as `deferred`). Nothing
  is stored for it, so a later check that finds the range tries it again and outputs
  `failed` again until an operator fixes the cause.

Both are logged at WARNING and counted in `DerivedSourceRecoveriesUnwritten{Outcome}`
(1.0.3). From 1.0.3 the same rule covers the work before the first write (the write
integration, the origin rendition) when every due item is recovered, so a run with no
live append due does not fail, and is not retried, because of a back-fill. 1.0.2 failed
that run. When a live append is due in the same run, a failure there fails the run as it
always has, because the live append needs that work. The source's ordered group still
waits for the run itself: a successful back-fill lengthens it by up to about 70 s (55 s
observed on a test deployment). 1.0.1 gave a recovered range 32 posts in the same failing step. A
live run's bound is unchanged.
