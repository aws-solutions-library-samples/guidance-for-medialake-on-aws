# Split Video

`split-video` · latest **1.0.0** · runs as `lambda`

> Cuts a video longer than a model can read (Pegasus on Bedrock: 2 h) into overlapping parts by stream copy, and passes a shorter one through as one part.

Cuts a video that is too long for a model into parts it can read, and passes a short one through untouched.

Amazon Bedrock refuses Pegasus on any file longer than two hours, whatever analysis window the request names: it measures the file. So a long recording has to be analysed as shorter files. At or under **Split above** (7,200 s) the video comes back as one part (the same object, offset 0, nothing copied). Longer, it is cut into the fewest equal parts of at most **Max part** (6,600 s), each but the first starting **Overlap** (60 s) early so anything across a cut is seen whole by one part.

Cuts are stream copies: no re-encode, so a part is exactly the source's pictures and sound and takes seconds to write. A stream copy starts on a keyframe, so each part starts at the keyframe at or before its planned start; `offsetSec` is that keyframe's time on the source. `keepFromSec` and `keepToSec` name the span each part is responsible for, so a consumer that merges the parts' results keeps each finding once.

Wire `output.parts` into Analyze Video's **Parts**. The parts are written under this node's run artifacts, which expire with the run's working data.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `source` |  | The video to split: 'sourceUri', or the upstream output's output_location.uri (a MediaConvert finalize) or uri. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `parts` |  | output.parts: one entry per part, in order, each with the part's s3 uri, its offset on the source and the span it keeps. One part (the source itself) when the video is short enough. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `sourceUri` | Source URI | `text` | config | `` |  | s3:// URI of the video, usually {{nodes.<finalize>.output.output_location.uri}}. Blank: the upstream output's output_location.uri, then uri. |
| `durationSeconds` | Duration (seconds) | `number` | config |  |  | The video's duration when the caller knows it, for example {{nodes.<finalize>.output.technical.duration_seconds}}. Blank: read from the file. |
| `splitAboveSeconds` | Split Above (seconds) | `number` | config | `7200` |  | Videos at or under this length pass through as one part. Default 7200, Amazon Bedrock's Pegasus file limit. |
| `maxPartSeconds` | Max Part (seconds) | `number` | config | `6600` |  | Longest part to cut. Parts are equal, so a 2 h 6 min video at the default 6600 becomes two parts of about 63 min. Max part plus overlap must stay 30 s under 7200. |
| `overlapSeconds` | Overlap (seconds) | `number` | config | `60` |  | How much earlier than its kept span each part after the first starts, so something across a cut is seen whole by one part. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Cuts a video longer than a model can read (Pegasus on Bedrock: 2 h) into |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
