# Stitch Diarized Windows

`stitch-diarized-windows` · latest **1.0.0** · runs as `lambda`

> Collects every MOSS window after a map-items fan-out, de-duplicates overlapping seams, links speaker labels across windows by overlap co-occurrence, and writes one asset-wide transcript.

Collects every window of a long-form MOSS transcription after a `map-items` fan-out of
`transcribe-window-submit`, and joins them into one asset-wide
[`speech-transcript.v1`](../../../contracts/speech-transcript/README.md) document.

### When to use it

Downstream of the Map in a windowed diarizing-transcription pipeline. An asset up to the single-pass
window plans as one window, so this node is also the degenerate single-window case: one
MOSS call, no seams, every native speaker mapped to a `SPEAKER_xx` by first appearance.

### What it does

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

### Gotchas

- `overlapSeconds` must match the overlap the fan-out was planned with; the seam cut is
  derived from it.
- A failed or unreadable window is a warning and marks the document `incomplete`
  (`window_failed`) unless `failOnIncompleteWindow` is true.
- The node is deterministic: identical window documents always produce the identical
  stitched document and speaker labelling.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `map_result` |  | map-items' output (reduce strategy 'manifest') from a fan-out whose processor was transcribe-window-submit: manifest_uri and per-chunk outputs carrying job_id, index, start and end. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `transcript` |  | The asset-wide stitched document URI, its status and speaker scope, the sentence list build-diarization-output reads, and the voiceprint utterances the optional voiceprint pass resolves. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `overlapSeconds` | Overlap seconds | `number` | config | `120` |  | The overlap between adjacent windows, in seconds. The seam cut is the next window's start plus half this. Must match the plan-time-windows overlap used for the fan-out. |
| `minLinkSeconds` | Min link seconds | `number` | config | `3` |  | A pair of local speakers is linked across a seam only if they co-occur for at least this many seconds in the overlap. Guards against a chance one-word overlap binding two different people. |
| `minLinkFraction` | Min link fraction | `number` | config | `0.5` |  | A linked pair must also co-occur for at least this fraction of EACH side's overlap speech. Both the seconds floor and this fraction must hold. |
| `voiceprintSegmentsPerSpeaker` | Voiceprint segments per speaker | `number (integer)` | config | `5` |  | When any speaker is unlinked, emit up to this many of the longest eligible segments for every (window, native) speaker as voiceprint_utterances, so the voiceprint pass can resolve them. |
| `voiceprintMinSegmentSeconds` | Voiceprint min segment seconds | `number` | config | `1.5` |  | A segment shorter than this is never offered as a voiceprint utterance — too little clean audio to characterise a voice. |
| `failOnIncompleteWindow` | Fail on incomplete window | `boolean` | config | `false` |  | When true a window whose job failed or whose document fails validation fails the node. When false (default) that window is recorded as a warning and the stitched document is marked incomplete (window_failed). |
| `languageFallback` | Language fallback | `text` | config | `en` |  | The language tag used when no window reported one. |
| `representationId` | Representation id | `text` | either |  |  | Optional id of the 16 kHz mono representation the windows were decoded from, recorded on the stitched document's timeline rendition. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Collects every MOSS window after a map-items fan-out, de-duplicates |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
