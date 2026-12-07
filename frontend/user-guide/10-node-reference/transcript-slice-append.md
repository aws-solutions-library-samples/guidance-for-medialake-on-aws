# Transcript Slice Append

`transcript-slice-append` · latest **1.0.0** · runs as `lambda`

> Adds one chunk's transcript cues to a transcript lane that grows while the video uploads, keeping the slices other chunks already published.

Adds one chunk's transcript cues to a transcript lane (`audio.transcript` by default) that
grows while a video is still uploading. Streaming Transcode announces a padded audio stem
per transcript chunk; one Streaming Transcript run per chunk transcribes it and hands the
cues to this node, which publishes them as the chunk's slice of the lane.

### How it works

- Moves each cue onto the asset timeline (Stem Offset) and keeps only the words that START
  inside the chunk's slice. The stem's padding (a couple of seconds either side) belongs to
  the neighbouring chunks, whose own stems carry it with the context around it, so each word
  is published once. A cue that crosses the slice edge (Amazon Transcribe returns one cue
  for unpaused speech, found live) is cut to its words inside the slice; the Models Service
  returns cue times only, so a word's time is estimated from its position in the cue's text.
  Ids are deterministic per slice, so a re-run replaces its own rows.
- Reads the lane's production version, keeps every row that does not start in this slice,
  adds this chunk's cues and publishes the result with that version as its base. The Asset
  Service refuses the write when another chunk published in between; the node reads again
  and retries.
- Reads the lane back and confirms its slice is there. That covers two chunks both creating
  a lane that does not exist yet, and a lane over 1,000 rows (published as an assembly,
  which takes no base).

### Gotchas

- Every chunk publishes a full lane version: a 1 h video in 15 s chunks makes 240 versions.
  Slice writes that replace a range in place (the live-source lane model) remove that; the
  templates switch to them when they land.
- A cue longer than the stem's tail padding that starts near the end of a slice is
  transcribed from a truncated stem; keep the padding at least as long as a typical cue.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `transcript` |  | Read Transcript's output for one chunk's padded audio: segments in the stem's own time ({timeRange, payload}). |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `written` |  | What was published for the slice. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `assetId` | Asset | `text` | config | `` |  | The asset whose lane grows. Usually {{nodes.<trigger>.output.params.item.asset_id}}. |
| `segmentsNamespace` | Lane | `text` | config | `audio.transcript` |  | The transcript lane. |
| `timeOffsetMs` | Stem Offset (ms) | `text` | config | `` |  | Where the chunk's audio starts on the asset timeline; added to every cue. Streaming Transcode's item.offset_ms. |
| `sliceStartMs` | Slice Start (ms) | `text` | config | `` |  | Start of the slice this chunk owns. Only cues that start inside the slice are published; the padding's cues belong to the neighbours. |
| `sliceEndMs` | Slice End (ms) | `text` | config | `` |  | End of the slice (exclusive). |
| `producerLabel` | Producer Label | `text` | config | `Streaming transcript` |  | How the lane version names the method that wrote it. |
| `maxAttempts` | Max Attempts | `number (integer)` | config | `8` |  | Read-merge-publish rounds before failing, when other chunks keep publishing in between. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Adds one chunk's transcript cues to a transcript lane that grows while the |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
