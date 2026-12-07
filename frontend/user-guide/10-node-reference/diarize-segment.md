# Diarize Segments

`diarize-segment` · latest **1.0.0** · runs as `lambda`

> Reads a finished speaker-segmentation job and emits two timelines: speech and overlap. Pair it with Submit Speaker Segmentation across a Wait For Async Job step.

Reads a finished speaker-segmentation job and emits two timelines: speech and overlap. Pair it with Submit Speaker Segmentation across a Wait For Async Job step. Emits NO speaker identity, deliberately: pyannote runs as a sliding window (10 s at 1 s steps, per Media2Cloud V6's own config) and its local speaker indices are scoped to one window, so labels derived across windows merge different people — silently, since the output stays well formed. What survives a window boundary is the NUMBER of concurrent speakers, which is a function of the powerset class alone, so that is what this reports. Global identity comes later from voiceprint clustering over whole sentences. Overlap regions are not subtracted from speech regions: the embedding step takes a sentence's speech and removes the overlapped parts, so it needs both. Applies Media2Cloud V6's runtime vad_cfg durations.

### Inputs

- `job` — any. The resumed Wait For Async Job payload carrying the job handle.

### Outputs

- `output` — any. speech_regions and overlap_regions in seconds on the asset timeline, plus the model's own frame duration and frame count. No speaker identity.

Runs as `lambda`.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `job` |  | The resumed Wait For Async Job payload carrying the job handle. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `output` |  | speech_regions and overlap_regions in seconds on the asset timeline, plus the model's own frame duration and frame count. No speaker identity. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `min_speech_duration_sec` | Min speech duration sec | `number` | wired | `0.5` |  | A speech run shorter than this is model flicker, not speech. Dropping it avoids spending a voiceprint on audio too short for one — the embedding floor is 0.75 s. |
| `min_silence_duration_sec` | Min silence duration sec | `number` | wired | `0.3` |  | A silence shorter than this is a breath, not a boundary. Without it a normal sentence fragments into several regions. Applied BEFORE the flicker drop, so two halves of one word split by a short gap are joined and kept rather than dropped twice. |
| `speech_group_max_gap_sec` | Speech group max gap sec | `number` | wired | `1.0` |  | Two regions closer than this merge. Coarser than min_silence on purpose: that closes a gap inside a region, this joins adjacent ones. |
| `manifestUri` | Manifest Uri | `text` | wired |  |  | S3 URI of a map-items manifest whose chunks are per-chunk VAD outputs, for m2cv6's Map VAD processing fan-out. Absent collects a single segmentation job, which is the unchunked path. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Reads a finished speaker-segmentation job and emits two timelines: speech and |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
