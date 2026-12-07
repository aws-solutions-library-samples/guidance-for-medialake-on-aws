# Streaming Transcode

Encodes a video while its multipart upload is still arriving (S3 GetPart), into MP4
analysis clips as each closes and a full-length MP4 viewing proxy once the upload
completes. Runs on ECS Fargate for the life of the upload.

## How it works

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

## Proxy settings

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

## Inputs

The run's subject asset. Its source location is normally `receiving` (an upload in
progress, started by Object Ingest Started). A complete object is encoded too.

## Gotchas

- Only for sources decodable from the start (an MP4/MOV index before the media, MPEG-TS,
  Matroska). An MP4 with its index at the end cannot be streamed: the encoder would wait
  for the last part.
- Timeout (seconds) covers the upload AND the encode.
- The task stages the source on local disk; a source above Spool Limit fails the step.
