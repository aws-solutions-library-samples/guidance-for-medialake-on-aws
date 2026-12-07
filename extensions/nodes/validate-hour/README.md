# Validate Hour

Report-only validation of a live hour that `live-hour-interviews-incremental` analysed
window by window. It compares the hour's settled segments in pipeline state (`hour`)
with a whole-hour reference and writes the diff. It changes no entity, lane or segment,
and it never fails the hour.

- **Reference.** `reference: partition` (default) partitions the whole hour once more with
  the whole-hour prompt (`dialogue-interview-extraction-prompt`, the 1.1.0 hour pipeline's)
  over the hour's transcript lane, read by range. Speakers are labelled per window as
  `export-segment-transcript` labels them, so participant ids compare, and every cue
  carries an integer `id` for the prompt's evidence fields. The call is a queued Models
  Service job polled inside the step. A placeholder answer (`guard-partition-output`'s
  rules) is re-requested up to `maxRetries` times at `retryReasoningEffort` (default
  `high`): on live input the whole-hour call returned a placeholder on most first
  attempts at effort `low`, and an identical retry has the same odds.
  One call is not a stable reference: on a test deployment, identical whole-hour calls over one hour
  answered 6 to 10 interviews, and on three of four hours no two of them met the
  tolerances against each other. So the step makes `referenceSamples` calls (default 3,
  side by side; each placeholder retried up to `maxRetries` times) and uses their medoid,
  the sample that agrees most with the others. The report's `reference.consensus` gives
  each sample's interview count and score, the medoid, and how many sample pairs met the
  tolerances against each other (the reference's own noise).
  `reference: lane` compares with another producer's interview lane on the hour instead
  (`referenceLane`, default `editorial.interviews`). The shadow phase uses it against the
  hour pipeline's lane. That pipeline starts on the same completion event
  and writes its lane minutes later, so the step first waits up to
  `referenceWaitSeconds` (default 780, polled every 20 s) for the lane's history to hold a
  committed version, then reads its rows. Still none at the limit: `unavailable` (the hour
  pipeline writes nothing for an hour in which it found no interview).
- **Diff.** Back-to-back interviews, at most `fuseGapSeconds` apart (default 2), are fused
  on both sides first, because where a model splits one conversation is the least stable
  part of a partition; `fuseGapSeconds` 0 turns that off, and the unfused verdict is always
  in the report (`diff_unfused`, `within_tolerance_unfused`). Interviews are matched one
  to one, largest IoU first. The report gives the
  counts, each match's IoU, start and end offsets and participant overlap, the unmatched
  interviews on each side, the verdict against the tolerances (`countTolerance` 1,
  `minIoU` 0.9, `startToleranceSeconds` 30: the shadow phase's exit criteria) and the
  hour's dead-lettered actions.
- **Across a break.** Two interviews at most `breakFuseSeconds` apart (default
  300) with at least two speakers in common are one interview on both sides: an ad break or
  promo block inside an interview does not end it, and a different guest starts a new one.
  Lane rows of kind `ad_break` are not interviews, and the part rows of one interview (one
  `interviewEntityId`) are one span.
- **Where it goes.** The full report is the artifact `validate-hour.json`; its summary is
  stored in `hour.shadow.reference_diff` and returned. A verdict outside the tolerances
  emits `LiveHourValidationDisagreement`. A reference that cannot be had is reported as
  `degenerate` (a placeholder after every retry) or `unavailable` (no transcript, no
  committed reference lane within the wait, a failed or slow job).
- **Face checks (1.1.0, person-faces).** The report and its summary gain `faces`,
  read from the `hour-faces` pipeline document (slot `faces`, read only, mapped with
  `state_documents: {"faces": "hour-faces"}`): `hour_faces`, `named_faces`,
  `speaker_faces`, the faces' on-screen time (`on_screen_ms`) against the time the
  `appearances.people` lane covers (`lane_ms`, `lane_coverage`), the faces cursor and its
  gaps, and `collection_open` (the hour collection is expected to be open here, because
  the hour's face seal runs after this step). `status` is `ok`, `sealed`, `absent` (no
  faces document: faces off, or an hour without faces frames) or `unavailable`. A face
  check never fails the step.

## Versions

- **1.1.0**: the face checks. Otherwise 1.0.0.
- **1.0.0**: first version.
