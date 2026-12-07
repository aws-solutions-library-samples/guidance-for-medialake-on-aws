# Submit Voiceprints

`voice-embed-submit` · latest **1.0.0** · runs as `lambda`

> Submits one batch of utterances to WeSpeaker ResNet34-LM for 256-d voiceprinting and hands a job handle to a Wait For Async Job step. Pair it with Collect Voiceprints.

Submits one batch of utterances to WeSpeaker ResNet34-LM for 256-d voiceprinting and hands a job handle to a Wait For Async Job step. Pair it with Collect Voiceprints. The unit is a SENTENCE, which is Media2Cloud V6's clustering unit — its observed run trimmed 7 outliers from 263 sentences and floor(263 x 0.03) = 7 matches its 97th percentile exactly. Implements exclude_overlap: each utterance has the regions where two people spoke at once removed, and the surviving spans are concatenated into one utterance by the model. Measured against the real graph, excluding a one-second interjection from a five-second sentence moves the voiceprint an order of magnitude closer to a clean reference of the same voice — so an unexcluded overlap does not error, it produces a voiceprint sitting between two people. An utterance left with too little clean audio is reported with a reason, never dropped: it still carries transcript text.

### Inputs

- `utterances` — any. Sentences to voiceprint plus the overlap regions to exclude.

### Outputs

- `output` — any. event_source and job_id flat at the top, plus the utterances that were skipped and why. A null handle when nothing was embeddable.

Runs as `lambda`.

### 1.1.0

`utterances` takes the utterances as a value, read instead of `utterancesPath` when set
(`{{nodes.speakers_plan.output.sentences}}`). The live-hour pipeline lists a new stretch's
utterances in one step and stages its audio in the next, so they are not on this step's input.
An unresolved reference is refused.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `utterances` |  | Sentences to voiceprint plus the overlap regions to exclude. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `output` |  | event_source and job_id flat at the top, plus the utterances that were skipped and why. A null handle when nothing was embeddable. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `soft_embedding_min_sec` | Soft embedding floor (seconds) | `number` | config | `0.3` |  | m2cv6's embed_cfg.soft_embedding_min_sec. Utterances with at least this much clean audio but less than the main floor are still embedded, marked quality=low, excluded from clustering, and then assigned to the nearest speaker centroid. This is how short replies and back-channels get a speaker instead of none. Must be below the main floor; set them equal to disable the tier. |
| `audioUri` | Audio Uri | `text` | wired | `` |  | Explicit s3:// URI of the 16 kHz mono WAV the utterances were timed against. Leave blank to resolve via audioPath. |
| `audioPath` | Audio Path | `text` | wired | `audio_uri` |  | Dot path to the audio URI in the upstream payload. |
| `utterancesPath` | Utterances Path | `text` | wired | `sentences` |  | Dot path to the utterances to embed, each needing id, start and end. Sentences from split-sentences; speech regions from diarize-segment also work. |
| `utterances` | Utterances | `text` | wired | `` |  | 1.1.0: the utterances as a value (each with id, start and end), read instead of Utterances Path when set: a whole-value reference to a step that is not this step's input. An unresolved reference is refused. |
| `overlapPath` | Overlap Path | `text` | wired | `overlap_regions` |  | Dot path to the overlap timeline from diarize-segment. Each entry's span is removed from every utterance before embedding. |
| `exclude_overlap` | Exclude overlap | `boolean` | wired | `true` |  | Remove overlapped audio before voiceprinting, as Media2Cloud V6 does. Turning it off is a deliberate parity deviation: a voiceprint built over two voices sits between them in cosine space, and the clustering then merges two speakers or splits one. |
| `min_embedding_duration_sec` | Min embedding duration sec | `number` | wired | `0.75` |  | Minimum clean audio needed to build a voiceprint, from Media2Cloud V6's embed_cfg. Applied to the audio RETAINED after overlap exclusion, not the utterance's wall-clock span: a four-second sentence with three and a half seconds overlapped has half a second of usable voice. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Submits one batch of utterances to WeSpeaker ResNet34-LM for 256-d |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
