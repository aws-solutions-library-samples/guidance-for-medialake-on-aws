# Plan Alignment Windows

`align-window-plan` · latest **1.0.0** · runs as `lambda`

> Plans a transcript's word alignment into bounded batches of spans and emits them as 'items' for a Map Items fan-out, so no single alignment job covers a whole long programme.

Plans a transcript's word alignment into bounded batches of spans and emits them as 'items' for a Map Items fan-out of Submit Alignment Window, so no single alignment job covers a whole long programme.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `transcript` |  | The transcription step's output: the text to place in time, its segment-plane cues, and duration_seconds. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `items` |  | items: [{index, start, end, spans, transcript}] for Map Items, plus item_count, span_count and the digest of the whole transcript. Audio of 120 s or less is one item with spans null (the whole-buffer path). |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `transcriptPath` | Transcript path | `text` | config | `text` |  | Dotted path to the transcript text within the upstream payload. Defaults to 'text', which is what the transcription collect step emits. |
| `spanSeconds` | Alignment span budget (seconds) | `number` | config | `60` |  | Only used when the audio is longer than 120 s, the longest audio the aligner can encode in one forward pass. Above that the transcript is split into spans of roughly this length, cut at ASR cue boundaries so each crop lands in a pause. Same planning as Submit Word Alignment. |
| `batchSeconds` | Audio per alignment job (seconds) | `number` | config | `1200` |  | Most audio seconds one alignment job covers, gaps included. Consecutive spans are grouped into batches up to this extent, and each batch is one job. 120 to 3000: each job runs in a Lambda worker with a ~840 s ceiling, and the measured worst case is 0.21 s of model time per audio second, so the default of 1200 costs at most ~252 s. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Plans a transcript's word alignment into bounded batches of spans and emits |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
