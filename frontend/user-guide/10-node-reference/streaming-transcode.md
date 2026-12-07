# Streaming Transcode

`streaming-transcode` · latest **1.0.0** · runs as `ecs_fargate`

> Encodes a video while its multipart upload is still arriving: MP4 analysis clips announced as each closes, then a full MP4 viewing proxy once the upload completes.

Encodes a video while its multipart upload is still arriving (S3 GetPart), into MP4
analysis clips as each closes and a full-length MP4 viewing proxy once the upload
completes. Runs on ECS Fargate for the life of the upload.

### How it works

- Reads the upload's parts with GetPart as they land and keeps the object's bytes in
  order on local disk; parts that arrive out of order wait for the ones before them.
- One ffmpeg reads those bytes and writes both outputs; a read past the bytes received
  waits for them.
- Each clip is a normal MP4 that starts on a keyframe, with its start and end in source
  time. It is a whole number of embedding segments (Embedding Segment Length, default 6 s;
  a clip length is rounded to fit) and a keyframe opens every segment, so clips embedded
  with fixed segmentation of that length give one grid of segments across the asset.
  It is stored under the step's artifacts and announced as a fan-out item
  (`media-lake.fanout` / `FanOutItem`, topic Clip Topic, default `streaming-clips`), the
  shape Publish Event per Item sends: a pipeline subscribes with a Service Event Trigger
  on Fan-out Items and reads the clip as `params.item` (asset id, upload id, index,
  `start_ms` / `end_ms`, `segment_seconds`, URI). Streaming Clip Embeddings is that
  pipeline. A refused event is retried, then logged; the clip's record says
  `announced: false`.
- When the upload completes, the bytes encoded are checked against the completed object
  (the multipart ETag). A re-uploaded part or a part left out of the completion makes it
  encode again from the object, as attempt 2; clips are then published again.
- The full file is remuxed (no re-encode) into a conventional `faststart` MP4 and
  published to the managed plane, ready for Representation Register.

### Proxy settings

The defaults match the Default Video Pipeline's MediaConvert proxy (`proxy-1080p-padded`):

| MediaConvert proxy | Streaming transcode |
|---|---|
| QVBR quality 7, max 8 Mbps | CRF 20 with `-maxrate 8000k -bufsize 16000k`, the nearest x264 equivalent. Measured on 1080p: 6.8 Mbps and 46.1 dB PSNR, against MediaConvert's 6.6 Mbps and 46.5 dB |
| `Height` 1080, width from the aspect ratio, `AntiAlias` | `scale=-2:1080`, Lanczos |
| `Deinterlacer` `NORMAL` / `INTERPOLATE` | `bwdif` on frames flagged interlaced only |
| `PadVideo: BLACK` | `tpad` black frames, sized from the track durations in the index before the encode starts |
| `FramerateControl: INITIALIZE_FROM_SOURCE` | `-fps_mode cfr` at the source rate |
| `SceneChangeDetect`, a keyframe every 6 s | x264 scene cuts, a keyframe at every embedding segment boundary (Embedding Segment Length, default 6 s), which includes every clip boundary |
| AAC 128 kbps, 2.0, 48 kHz | AAC 128 kbps, stereo, 48 kHz |

Like the MediaConvert proxy, a source smaller than Max Height is scaled up to it. The
video starts at 0 and the clip times are source time, frame for frame: both `tee`
outputs keep the encoder's negative decode timestamps (`avoid_negative_ts=disabled`),
and the fragmented file writes its header after the first fragment (`delay_moov`).

### Inputs

The run's subject asset. Its source location is normally `receiving` (an upload in
progress, started by Object Ingest Started). A complete object is encoded too.

### Gotchas

- Only for sources decodable from the start (an MP4/MOV index before the media, MPEG-TS,
  Matroska). An MP4 with its index at the end cannot be streamed: the encoder would wait
  for the last part.
- Timeout (seconds) covers the upload AND the encode.
- The task stages the source on local disk; a source above Spool Limit fails the step.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `source` |  | The run's subject asset: a video whose multipart upload is in progress (started by Object Ingest Started, decodable from start), or one already complete. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `proxy` |  | H.264/AAC MP4 viewing proxy (managed origin) as a ready-to-register component, plus the analysis clips with their source time ranges. |
| `failure` |  | Emitted when the upload is aborted, the source cannot be decoded, or the encode fails. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `clip_seconds` | Clip Length (seconds) | `number (integer)` | config | `30` |  | Length of each MP4 analysis clip, rounded to a whole number of embedding segments (Segment Length) so every clip's segments sit on one grid across the asset. Each clip is announced as a fan-out item as it closes. |
| `segment_seconds` | Embedding Segment Length (seconds) | `number (integer)` | config | `6` |  | The fixed segment length the clips are embedded at (Marengo fixed segmentation takes 1-10 s; 6 is its default). Clips are a whole number of segments and a keyframe opens every segment, so clip N's first segment starts where clip N-1's last one ended. Set the embedding pipeline's segment length to the same value. |
| `clip_topic` | Clip Topic | `text` | config | `streaming-clips` |  | Fan-out topic each clip is announced on (media-lake.fanout / FanOutItem). A pipeline that processes one clip subscribes with a Service Event Trigger on Fan-out Items and Detail Filter {"topic": ["<this topic>"]}, and reads the clip as params.item. |
| `transcript_stems` | Transcript Chunks | `boolean` | config | `true` |  | Also write the arriving audio as padded chunks for a transcript made during the upload, announced on Transcript Topic. A source with no audio writes none. |
| `transcript_chunk_seconds` | Transcript Chunk (seconds) | `number (integer)` | config | `15` |  | How much of the timeline each transcript chunk owns. Shorter chunks put words on the lane sooner; Amazon Transcribe bills per second with no minimum. |
| `transcript_padding_seconds` | Transcript Padding (seconds) | `number` | config | `2` |  | Audio from the neighbouring chunks added either side of each chunk, so a line spoken across a boundary is heard whole by the chunk it starts in. A chunk is announced this long after its audio arrives. |
| `transcript_topic` | Transcript Topic | `text` | config | `streaming-transcript-chunks` |  | Fan-out topic each transcript chunk is announced on; Streaming Transcript subscribes to it. The item carries audio_uri, offset_ms (where the chunk's audio starts on the asset timeline), slice_start_ms / slice_end_ms (the part of the timeline it owns) and final. |
| `max_height` | Max Height | `number (integer)` | config | `1080` |  | Frame height of the proxy and clips; the width follows the aspect ratio. As with the MediaConvert proxy, a smaller source is scaled up to this height. |
| `crf` | Quality (CRF) | `number (integer)` | config | `20` |  | H.264 constant rate factor: lower is better and larger. 20 matches the Default Video Pipeline's MediaConvert proxy (QVBR 7) in size and quality on 1080p material. |
| `preset` | Encoder Preset | `select` | config | `veryfast` |  | x264 speed preset. Faster presets keep up with faster uploads at some cost in size. |
| `max_bitrate_kbps` | Max Bitrate (kbps) | `number (integer)` | config | `8000` |  | Video bitrate cap, enforced with a buffer of twice this size, like the MediaConvert proxy's QVBR maximum. |
| `audio_bitrate_kbps` | Audio Bitrate (kbps) | `number (integer)` | config | `128` |  | AAC stereo bitrate of the proxy and clips. |
| `audio_sample_rate` | Audio Sample Rate (Hz) | `number (integer)` | config | `48000` |  | AAC sample rate of the proxy and clips. A rate AAC does not support falls back to 48000. |
| `pad_video` | Pad Short Video | `boolean` | config | `true` |  | When the audio runs longer than the video, add black frames so the proxy is as long as the source, like the MediaConvert proxy's PadVideo. Read from the source's index before the encode starts. |
| `spool_limit_gb` | Spool Limit (GB) | `number` | config | `150` |  | Largest source the task stages on its local disk (200 GiB). A larger upload fails the step rather than filling the disk. |
| `timeout_seconds` | Timeout (seconds) | `number (integer)` | config | `28800` |  | Wall-clock budget for the whole step, upload included: the Step Functions state timeout. Size it to the slowest upload plus the encode. |
| `heartbeat_seconds` | Heartbeat Window (seconds) | `number (integer)` | config | `600` |  | How long the state waits between container heartbeats before failing. The container heartbeats every 60 s, so this only fires when the task never started or died without reporting. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Encodes a video while its multipart upload is still arriving: MP4 analysis |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
