# Link Speakers By Voiceprint

`link-speakers-by-voiceprint` · latest **1.0.0** · runs as `lambda`

> Resolves speakers that overlap co-occurrence left unlinked across windows by voiceprint (WeSpeaker via the Models Service), writing a new relinked speech-transcript document.

The optional voiceprint fallback for cross-window speaker linking. It resolves speakers that
`stitch-diarized-windows` could not link by overlap co-occurrence — typically someone who
reappears after an hour and never speaks inside a window overlap — and writes a new relinked
[`speech-transcript.v1`](../../../contracts/speech-transcript/README.md) document.

### When to use it

Only when the pipeline enables voiceprint linking. Wire it directly
after `stitch-diarized-windows`, with `transcriptRef` set to the stitch node's
`transcript_uri` and `audioUri` set to the ASR derivative the windows were transcribed from.

### What it does

- Reads the stitched document named by `transcriptRef` and the stitch node's
  `voiceprint_utterances`.
- When there are utterances (only when some speaker is unlinked), voiceprints them with the
  deployed `wespeaker-voxceleb-resnet34-lm-onnx` model through the Models Service — the same
  `audio-embed` request `voice-embed-batches` sends — and waits for the job inline
  (`maxWaitSeconds`). When there are none it calls no model. A pre-computed
  `embeddings_artifact` from `voice-embed` on the input is used instead if present.
- Computes a centroid per global speaker over its member natives, and per unlinked local
  speaker over its own natives. For each unlinked speaker it picks the best global centroid
  at or above `similarityThreshold` (cosine on L2-normalised vectors, matching
  `cluster-speakers`), **never** a global whose members are only in the same window(s).
- Relabels matched speakers to the chosen global (`speaker_source: voiceprint_link`),
  recomputes `speaker_scope`, and relabels speaker ids to contiguous `SPEAKER_xx`.
- Writes a **new** document (`relinked_transcript.json`) — it never overwrites the stitch
  node's `stitched_transcript.json` — and returns the applied `links`.

### Gotchas

- It is a **no-op pass-through** when the transcript has nothing left to link
  (`speaker_scope: asset`) or there are no embeddings: the document is re-emitted unchanged
  and `links` is empty.
- It never merges two native speakers of the same window; MOSS already says they are
  different people.
- It is deterministic: identical transcript and embeddings always produce the identical
  relinked document and `links`.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `transcript` |  | stitch-diarized-windows output: transcript_uri and voiceprint_utterances. A pre-computed voice-embed embeddings_artifact on the input is also accepted. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `transcript` |  | The new relinked document URI, its recomputed speaker scope, the sentence list build-diarization-output reads, and the voiceprint links applied. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `transcriptRef` | Transcript reference | `text` | either |  |  | Whole-value reference to the stitch node's transcript_uri (the stitched speech-transcript document to relink). Falls back to the primary input's transcript_uri when unset. |
| `similarityThreshold` | Similarity threshold | `number` | config | `0.6` |  | Accept a voiceprint link at or above this cosine similarity on L2-normalised vectors. 0.6 matches cluster-speakers' convention so the two speaker-identity paths agree. |
| `audioDurationSeconds` | Audio duration seconds | `number` | either |  |  | Optional asset audio duration reported on the output; defaults to the transcript's own duration when unset. |
| `audioUri` | Audio URI | `text` | either |  |  | s3:// URI of the 16 kHz mono ASR derivative to voiceprint. Required only when there are speakers to link. |
| `utterancesRef` | Utterances reference | `text` | either |  |  | Whole-value reference to the stitch node's voiceprint_utterances. Falls back to the primary input's voiceprint_utterances when unset. |
| `minEmbeddingSeconds` | Minimum embedding seconds | `number` | config | `0.75` |  | Utterances shorter than this are not voiceprinted. |
| `maxWaitSeconds` | Max wait seconds | `number` | config | `240` |  | How long to wait inline for the embedding job. |
| `pollIntervalSeconds` | Poll interval seconds | `number` | config | `3` |  | Seconds between embedding-job polls. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Resolves speakers that overlap co-occurrence left unlinked across windows by |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
