# Stitch Diarized Windows

Collects every window of a long-form MOSS transcription after a `map-items` fan-out of
`transcribe-window-submit`, and joins them into one asset-wide
[`speech-transcript.v1`](../../../contracts/speech-transcript/README.md) document.

## When to use it

Downstream of the Map in a windowed diarizing-transcription pipeline. An asset up to the single-pass
window plans as one window, so this node is also the degenerate single-window case: one
MOSS call, no seams, every native speaker mapped to a `SPEAKER_xx` by first appearance.

## What it does

- **Fetches** each window's finished job off the map manifest and reads its
  `result.output.transcriptUri` (a window `speech-transcript.v1` document) with
  `ctx.s3.get_json`, validating each against the contract's semantic rules before use.
- **De-duplicates seams** by the overlap-midpoint rule: the cut between adjacent windows is
  `next.start + overlapSeconds/2`, and a segment is kept by the side its midpoint falls on.
  A segment is never split or shortened. Each seam reports segments dropped from each side,
  text present on only one side (possible loss) and near-duplicate text kept twice.
- **Links speakers across windows** by overlap co-occurrence: a Hungarian assignment on the
  per-seam co-occurrence seconds, accepted only above both `minLinkSeconds` and
  `minLinkFraction` of each side's overlap speech, chained across all seams with union-find.
  Two native speakers of the same window are never merged. An unlinked local speaker becomes
  its own global with a warning, and the document is then `speaker_scope: window_partial`.
- **Writes** the stitched document to the execution prefix and returns the sentence list
  `build-diarization-output` reads plus, when any speaker is unlinked, the
  `voiceprint_utterances` the optional `link-speakers-by-voiceprint` pass resolves.

## Gotchas

- `overlapSeconds` must match the overlap the fan-out was planned with; the seam cut is
  derived from it.
- A failed or unreadable window is a warning and marks the document `incomplete`
  (`window_failed`) unless `failOnIncompleteWindow` is true.
- The node is deterministic: identical window documents always produce the identical
  stitched document and speaker labelling.
