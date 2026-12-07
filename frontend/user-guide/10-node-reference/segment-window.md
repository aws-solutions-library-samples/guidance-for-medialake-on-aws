# Segment VAD Chunk

`segment-window` · latest **1.0.0** · runs as `lambda`

> Runs speaker segmentation (VAD) over ONE fixed chunk of a long asset — submits its own async Models job and polls for it, so N chunks run concurrently as N Map iterations and the pipeline pays the…

Runs speaker segmentation (VAD) over ONE fixed chunk of a long asset — submits its own async Models job and polls for it, so N chunks run concurrently as N Map iterations and the pipeline pays the slowest chunk rather than the sum. This is the worker of Media2Cloud V6's 'Map VAD processing': m2cv6 cuts the asset into fixed_chunk_size_secs (720) exact-boundary chunks and one VAD invocation handles each, so no asset depends on a single segmentation call finishing. It exists as one node rather than reusing Submit Speaker Segmentation -> Wait For Async Job -> Collect Speaker Segmentation because Map Items' processor is a single Lambda-backed node and that chain is three nodes across an async boundary. Emits regions in CHUNK-LOCAL time plus the offset the image actually cropped at; Collect Speaker Segmentation folds the chunks, rebases them, and does the speech-group merge across the boundaries.

### Inputs

- `chunk` — any. Plan Time Windows' output, whose 'items' hold this iteration's chunk. Exactly one chunk per invocation — this node reports a single chunk offset, so a chunk list of more than one would make the fold stack them. The audio is NOT read from here (a chunk carries a timeline, not a file), so audioUri must be configured.

### Outputs

- `regions` — any. speech_regions and overlap_regions in CHUNK-LOCAL time, plus chunk_start_sec (where this chunk's frame 0 sits in the asset, from the sample index the image cropped at), frame_duration_sec, num_frames, and the job id and wait. Collect Speaker Segmentation reads exactly these keys when folding a map manifest.

Runs as `lambda`.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `chunk` |  | Plan Time Windows' output, whose 'items' hold this iteration's chunk. Exactly one chunk per invocation — this node reports a single chunk offset, so a chunk list of more than one would make the fold stack them. The audio is NOT read from here (a chunk carries a timeline, not a file), so audioUri must be configured. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `regions` |  | speech_regions and overlap_regions in CHUNK-LOCAL time, plus chunk_start_sec (where this chunk's frame 0 sits in the asset, from the sample index the image cropped at), frame_duration_sec, num_frames, and the job id and wait. Collect Speaker Segmentation reads exactly these keys when folding a map manifest. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `audioUri` | Audio (s3:// URI) | `text` | config |  |  | The 16 kHz mono ASR derivative. Required rather than inferred: a Map iteration's input is its chunk of the timeline and carries no audio, so there is nothing to fall back to, and falling back to a stale key would segment the wrong asset and report success. Every chunk crops this SAME unchanged file. |
| `maxWaitSeconds` | Max wait for this chunk (seconds) | `number` | config | `780` |  | How long to poll this chunk's job before refusing. Sits under the node's 870 s timeout with room for the middleware's own guard, so this refusal is what an operator sees rather than a SIGALRM. |
| `pollIntervalSeconds` | Poll interval (seconds) | `number` | config | `10` |  | Seconds between job-status polls. 10 s bounds the overshoot past completion to 10 s at a negligible request cost. |
| `transientRetries` | Transient retries | `number` | config | `1` |  | How many times a chunk whose job failed for an INFRASTRUCTURE reason (signature skew, throttle, service unavailable) is resubmitted inside this same invocation. Resubmitting here rather than retrying the Step Functions iteration is load-bearing: the Models client keys idempotency on a per-invocation call index, so a retry of the whole iteration presents the same key and is handed the same failed job back forever. |
| `min_speech_duration_sec` | Minimum speech duration (seconds) | `number` | config | `0.5` |  | m2cv6's vad_cfg.min_speech_duration_sec. A speech run shorter than this is a flicker, not speech. Applied PER CHUNK, which is where m2cv6 applies it too. |
| `min_silence_duration_sec` | Minimum silence duration (seconds) | `number` | config | `0.3` |  | m2cv6's vad_cfg.min_silence_duration_sec. A gap shorter than this is a breath, not a boundary. |
| `speech_group_max_gap_sec` | Speech group max gap (seconds) | `number` | config | `1.0` |  | m2cv6's vad_cfg.speech_group_max_gap_sec. Set here only so a chunk's own regions merge consistently; the merge that DECIDES speech groups runs again in Collect Speaker Segmentation across the chunk boundaries, because two regions 0.4 s apart are one group and a 720-second boundary landing in that gap would otherwise invent a speaker turn. |
| `audioS3Uri` | Audio S3 Uri | `text` | wired |  |  | Accepted alias for audioUri, so a pipeline copied from transcribe-window's wiring resolves. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Runs speaker segmentation (VAD) over ONE fixed chunk of a long asset — |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
