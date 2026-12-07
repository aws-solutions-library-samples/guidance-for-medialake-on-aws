# Audio Proxy (ffmpeg)

`audio-proxy` · latest **1.0.0** · runs as `ecs_fargate`

> Transcodes the audio essence of any ffmpeg-decodable source (WAV, FLAC, MP3, AIFF, OGG, WMA, M4A, and the audio track of any supported video container) into a standardized MP3 listening proxy —…

Transcodes the audio essence of any ffmpeg-decodable source (WAV, FLAC, MP3, AIFF, OGG, WMA, M4A, and the audio track of any supported video container) into a standardized MP3 listening proxy — broadly playable in browsers and a compatible input for downstream AI analysis. The source is streamed straight from S3 and never staged on local disk, so full-length stems can be extracted from multi-gigabyte originals. It runs on ECS Fargate (execution_pattern ecs_fargate), so the transcode is not bounded by Lambda's 15-minute ceiling: the state's timeout_seconds (default 4 hours) is the only wall clock, which large source videos need. The proxy is written to the managed Derived bucket with a tenant-scoped key and emitted as a ready-to-register managed component for representation-register.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `source` |  | The original/source media to extract audio from — an audio file, or a video whose audio track becomes the stem. Resolved from the upstream ingest payload (detail.uri / location.uri / s3_uri / bucket+key) or an explicit Source URI. Read by streaming, so source size is not bounded by local storage. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `proxy` |  | MP3 listening proxy (managed origin) + a ready-to-register component under output.proxy. |
| `failure` |  | Emitted when audio decoding or transcoding fails. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `source_uri` | Source URI | `text` | config | `` |  | Optional explicit s3:// URI of the source media. Leave blank to auto-resolve from the upstream payload (detail.uri / location.uri / s3_uri / bucket+key, or the canonical asset path). |
| `asset_id` | Asset ID | `text` | config | `` |  | Asset the proxy belongs to (used for the Derived key + downstream registration). Defaults to the ingest asset id resolved from the upstream payload. |
| `audio_bitrate_kbps` | Audio Bitrate (kbps) | `number (integer)` | config | `128` |  | MP3 bitrate for the proxy in kilobits per second. |
| `sample_rate` | Sample Rate | `select` | config | `48000` |  | Output sample rate in Hz. |
| `channels` | Channels | `select` | config | `2` |  | Output channel count (multichannel sources are downmixed). |
| `timeout_seconds` | Timeout (seconds) | `number (integer)` | config | `14400` |  | Wall-clock budget for the whole transcode — the Step Functions state timeout. The Fargate task is stopped and the node fails with States.Timeout when exceeded. Size it to your longest expected source (roughly real-time decode: a 3-hour source needs at least ~3 hours plus margin). |
| `heartbeat_seconds` | Heartbeat Window (seconds) | `number (integer)` | config | `600` |  | How long the state waits between container heartbeats before failing with States.HeartbeatTimeout. The container heartbeats every 60s for its whole life, so this window only fires when the task never started (image pull failure, capacity) or died without reporting. Raise it only if task cold starts in your environment exceed the default. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Transcodes the audio essence of any ffmpeg-decodable source (WAV, FLAC, MP3, |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
