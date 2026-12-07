# Voiceprint Utterances (Batched)

`voice-embed-batches` · latest **1.0.0** · runs as `lambda`

> Voiceprints every utterance of an asset across as many requests as the model will take.

Voiceprints every utterance of an asset across as many requests as the model will take. The Models Service caps one request at 200 regions (its own schema's .max(200), lower than the serving image's 256), so Submit Voiceprints refuses above that and an asset with more utterances could not be voiceprinted at all — a 61-minute asset has 441. This node replaces Submit Voiceprints -> Wait For Async Job: it grades the utterances into the same high/low tiers, splits them into batches of at most 200, submits EVERY batch before waiting on any, and waits on all of them under one budget so the wall cost is the slowest batch rather than the sum. It deliberately does NOT merge, account or write the voiceprint artifact — Collect Voiceprints does that, unchanged, so a batched asset and an unbatched one cannot disagree about the same audio.

### Inputs

- `utterances` — any. Split Sentences' output, or Diarize Segment's speech regions. Each needs numeric start/end; an id is used when present and the list index otherwise.

### Outputs

- `voiceprints` — any. items_artifact (the concatenated raw vectors, by reference rather than inline — 441 of them is over a megabyte), batch_count, the skipped utterances with their reasons, and the metadata Collect Voiceprints needs: embeddable_ids, utterance_times and utterance_quality.

Runs as `lambda`.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `utterances` |  | Split Sentences' output, or Diarize Segment's speech regions. Each needs numeric start/end; an id is used when present and the list index otherwise. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `voiceprints` |  | items_artifact (the concatenated raw vectors, by reference rather than inline — 441 of them is over a megabyte), batch_count, the skipped utterances with their reasons, and the metadata Collect Voiceprints needs: embeddable_ids, utterance_times and utterance_quality. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `audioUri` | Audio (s3:// URI) | `text` | config |  |  | The 16 kHz mono WAV the utterance times were measured against. Falls back to audioPath in the input. Must be the same audio the times came from, or every span crops the wrong moment. |
| `utterancesPath` | Utterances path | `text` | config | `sentences` |  | Dot path to the utterance list in the primary input. |
| `overlapRegions` | Overlap regions (reference) | `text` | config |  |  | The overlapped-speech timeline, as a whole-value reference. Overlapped audio is REMOVED from an utterance before it is graded or sent, because audio another speaker is talking over cannot characterise this one's voice. Normally supplied as a reference because Diarize Segment is not this node's primary upstream. |
| `exclude_overlap` | Exclude overlapped speech | `boolean` | config | `true` |  | On by default, matching m2cv6. Turning it off sends whole utterances including any part another speaker is talking over, which biases the voiceprints toward whoever is louder. |
| `min_embedding_duration_sec` | High-tier floor (seconds) | `number` | config |  |  | m2cv6's embed_cfg.min_embedding_duration_sec, applied to the audio RETAINED after overlap removal. The high tier is the only one that votes on how many speakers there are. |
| `soft_embedding_min_sec` | Soft-tier floor (seconds) | `number` | config |  |  | m2cv6's embed_cfg.soft_embedding_min_sec. Between this and the high floor live short replies — 'yeah', 'right' — which are embedded, excluded from clustering, then assigned to the nearest centroid. Setting it equal to the high floor disables the tier and is why unattributed sentences appear. |
| `maxRegionsPerRequest` | Regions per request | `number` | config | `200` |  | The most regions one request may carry. 200 is the MODELS SERVICE's cap, not the serving image's 256: the Zod schema for input.regions ends .max(200), so a larger request is rejected at the REST boundary with "Invalid request body" — naming neither the field nor the limit — and never reaches the image. Lower it only to reduce per-request size; raising it moves the refusal from this node to an opaque API rejection, which is the thing this node exists to prevent. |
| `maxWaitSeconds` | Max wait for the batches (seconds) | `number` | config | `780` |  | How long to poll every batch's job before giving up. Kept under the node's own 870 s timeout with room for the middleware's timeout guard, so an overrun surfaces as this node's message naming the outstanding batches rather than as a SIGALRM. |
| `pollIntervalSeconds` | Poll interval (seconds) | `number` | config | `5` |  | Shorter than the transcription fan-out's 10 s because an embedding batch finishes in seconds to tens of seconds, and a longer interval would spend most of the wall waiting past completion. |
| `transientRetries` | Retries on an infrastructure failure | `number` | config | `1` |  | How many times a batch whose job failed for an INFRASTRUCTURE reason — a signature skew, a throttle, a connection reset — is resubmitted. Failures about the work itself are never retried. The resubmission happens inside the same invocation, which is what gives it a new idempotency key and therefore a new job. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Voiceprints every utterance of an asset across as many requests as the model |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
