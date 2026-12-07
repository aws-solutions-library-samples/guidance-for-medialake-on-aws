# Submit Speaker Segmentation

`diarize-segment-submit` · latest **1.0.0** · runs as `lambda`

> Submits one audio chunk to pyannote segmentation-3.0 and hands a job handle to a Wait For Async Job step.

Submits one audio chunk to pyannote segmentation-3.0 and hands a job handle to a Wait For Async Job step. Pair it with Diarize Segments, which reads the finished job and emits speech and overlap regions. Async by necessity rather than because the model is slow: a node reaches the Models Service through API Gateway, whose 29-second timeout is a hard limit, and a request carries a cold start plus a model download plus inference over a chunk whose size the pipeline chooses — Media2Cloud V6's own fixed chunk is 720 seconds. Serving it inline would make the legal chunk size a function of a gateway timeout.

### Inputs

- `audio` — any. One chunk of the asset's ASR audio derivative.

### Outputs

- `output` — any. event_source and job_id flat at the top of the payload, which is the shape Wait For Async Job reads.

Runs as `lambda`.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `audio` |  | One chunk of the asset's ASR audio derivative. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `output` |  | event_source and job_id flat at the top of the payload, which is the shape Wait For Async Job reads. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `audioUri` | Audio Uri | `text` | wired | `` |  | Explicit s3:// URI of the 16 kHz mono WAV to segment. Leave blank to resolve from the upstream payload via audioPath. |
| `audioPath` | Audio Path | `text` | wired | `audio.s3_uri` |  | Dot path to the 16 kHz mono PCM audio for this chunk, produced upstream by audio-normalize's ASR derivative. The sample rate is the model's, not a preference — the serving image refuses a different one rather than resampling. |
| `windowSeconds` | Window Seconds | `number` | wired |  |  | Sliding window length. Leave null for the model's m2cv6 default of 10 s. This is a correctness constraint rather than a performance knob: one forward pass can express at most 3 concurrent speakers, so a longer window loses voices from a larger group — silently, since the output stays a valid 3-speaker segmentation. |
| `stepSeconds` | Step Seconds | `number` | wired |  |  | Advance between windows. Null for m2cv6's 1 s. A smaller step gives each frame more overlapping estimates to average. |
| `batchSize` | Batch Size | `number (integer)` | wired |  |  | Windows per forward pass. Null for m2cv6's 32. At a 1 s step a 360 s chunk is 351 windows, so batching is the difference between one pass and 351. |
| `logitsUri` | Logits Uri | `text` | wired | `` |  | Optional s3:// destination for the raw per-window logits. The pipeline does not read them — it reads the run-length-encoded speaker counts — so this exists only to diff a native run against an m2cv6 one. |
| `chunkPath` | Chunk Path | `text` | wired |  |  | Dot path in the upstream payload to this invocation's {start, end} chunk, for m2cv6's Map VAD fan-out. Absent segments the whole asset. |
| `chunk` | Chunk | `json` | wired |  |  | This invocation's {start, end} chunk in seconds, when the pipeline passes it directly rather than by path. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Submits one audio chunk to pyannote segmentation-3.0 and hands a job handle |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
