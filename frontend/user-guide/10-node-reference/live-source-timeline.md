# Live Source Timeline

`live-source-timeline` · latest **1.0.1** · runs as `lambda`

> Writes a TAMS media event onto the source asset's timeline, mints and times the derived assets the head moved through, and passes on a closed write-back range left without its own store Source.

The media step of the **Default TAMS Pipeline** (package *TAMS Default Pipelines*). On a
`TamsFlowSegmentsAdded` or `TamsSourceIdle` event it writes the source asset's media
timeline (`head = max(event head, stored head)`, the stored start, the event's
`report_interval`; `TamsSourceIdle {complete}` also ends it) and mints and times every
derived asset the head moved through, at most 24 a run.

- **First write.** Once per source it reads the first segment of each playing flow and the
  first playing flow's document (2 store requests for a muxed source, 3 for a split one)
  for `start`, `availableFrom` and `segmentDuration`.
- **Idempotent.** The head never moves back, mints are keyed on the derivation, and a
  `409 MEDIA_TIMELINE_CONFLICT` for an event at or before the newly stored head is a
  no-op (`skipped: older_event`). A replayed, reordered or superseded event recomputes the
  same ranges.
- **Write-back** goes to every derived range that ends after the source's `writeSince`
  (1.0.1; 1.0.0 needed it to start there, so the range open when write-back was turned on
  never got its own store Source).
- **Write-back recovery** (1.0.1). A closed range whose own store Source was left short
  (an outage) or never written is touched by no later event. Once per 300 s of media the
  head moves through, and on `TamsSourceIdle {complete}`, the node reads closed
  write-back ranges (the two newest and a slice of the older ones that rotates, so each is
  read in turn) and passes the first without an attached own Source on as `recovered`,
  one a run, for Derived Source Write and Derived Source Attach to finish. Only registered
  ranges the origin still holds whole are read, and a failed read skips recovery for that
  run instead of failing it. 1.0.2 reads up to ten (1.0.1: six) and keeps the older slice
  on the same ranges for 6 checks, so a range found there is passed on again until Derived
  Source Write (8 posts a run) has finished it; a full pass over N older ranges takes
  about N / 8 × 30 minutes of media.
- **Process again from.** An operator's republish carries `reprocess_from`, which replaces
  the stored head as the start of the ranges recomputed.

Wire `derived-source-write` after a Conditional Branch on `any_write_back`. It calls the
platform as the `live-source-node` service identity, which the pipeline's role gets
because its body holds this node.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `trigger` *(required)* |  | TamsFlowSegmentsAdded or TamsSourceIdle: the trigger's event_params declare connector_id, source_ref, asset_id, head, report_interval, idle_kind and reprocess_from. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `timeline` |  | The timeline written and every derived asset it touched, with what derived-source-write's batch rule reads. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.1` | 2026-12-20 | fix | Reads the clock from the watched source instead of assuming TAI. The TAMS connector |
| `1.0.0` | 2026-11-30 | feature | Initial release. Writes a TAMS media event onto the source asset's timeline, mints and |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
