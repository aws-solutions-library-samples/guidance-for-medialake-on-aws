# MediaConvert Proxy Finalize

`mediaconvert-proxy-finalize` · latest **1.0.0** · runs as `lambda`

> Validates MediaConvert transcoding outputs, extracts technical metadata, generates frame manifests, and emits the transcode output location for downstream copy + registration.

Validates MediaConvert transcoding outputs, extracts technical metadata, generates frame manifests, and emits the transcode output location for downstream copy + registration. Understands both job-handle shapes: flat output_paths and per-output output_plan. It also emits audio_stem_location + audio_technical when the job produced an audio_stem output, so the full-length audio can be copied and registered alongside the proxy, and it tolerates frames-only jobs: an output_plan with no proxy_video entry skips proxy validation and emits output_location as null (padded proxies must run as a separate MediaConvert job, because PadVideo requires every output group to carry an audio output and a frame-capture group cannot).

## Inputs

| Handle | Types | Description |
|---|---|---|
| `completion_result` |  | Completion result from wait-for-async-job node containing job_handle, terminal_status, output_paths |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `output_location` |  | Location of the transcode output in the connector/data bucket ({uri, bucket, key}) for the downstream copy + registration nodes. Null for frames-only jobs (2.x output_plan without a proxy_video entry). |
| `frame_manifest` |  | JSON manifest listing all extracted frame files with timestamps |
| `technical` |  | Technical metadata extracted from the proxy video (duration, resolution, codec, bitrate) |
| `audio_stem_location` |  | Location of the audio-only stem ({uri, bucket, key}) when the job produced an audio_stem output; null otherwise. Like every MediaConvert output it is conformed to the job's video timeline. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `frame_interval_seconds` | Frame Interval (seconds) | `number (integer)` | config | `1` |  | Interval between extracted frames in seconds (used for timecode calculation) |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Validates MediaConvert transcoding outputs, extracts technical metadata, |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
