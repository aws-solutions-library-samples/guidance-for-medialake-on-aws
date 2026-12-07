# Link Speakers By Voiceprint

The optional voiceprint fallback for cross-window speaker linking. It resolves speakers that
`stitch-diarized-windows` could not link by overlap co-occurrence — typically someone who
reappears after an hour and never speaks inside a window overlap — and writes a new relinked
[`speech-transcript.v1`](../../../contracts/speech-transcript/README.md) document.

## When to use it

Only when the pipeline enables voiceprint linking. Wire it directly
after `stitch-diarized-windows`, with `transcriptRef` set to the stitch node's
`transcript_uri` and `audioUri` set to the ASR derivative the windows were transcribed from.

## What it does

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

## Gotchas

- It is a **no-op pass-through** when the transcript has nothing left to link
  (`speaker_scope: asset`) or there are no embeddings: the document is re-emitted unchanged
  and `links` is empty.
- It never merges two native speakers of the same window; MOSS already says they are
  different people.
- It is deterministic: identical transcript and embeddings always produce the identical
  relinked document and `links`.
