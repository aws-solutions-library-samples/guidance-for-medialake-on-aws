# Streaming Video Pipeline

Transcodes a video while its multipart upload is still arriving, using S3 GetPart
through an S3 connector with `partIngest` (connector 3.8.0).

It runs only for uploads that can be decoded from their first part: an MP4/MOV whose
index (`moov`) comes before the media, a fragmented MP4, MPEG-TS or Matroska/WebM. The
connector decides this from part 1 and reports it on Object Ingest Started. An MP4 with
its index at the end cannot be decoded until the last part lands; Default Video Pipeline
(2.2.0 and later) handles those, and every other upload, and steps aside for these.

## What it does

1. **Streaming Transcode** starts when part 1 lands and runs until the upload completes.
   - Every 30 s of video (configurable, a whole number of 6 s embedding segments)
     becomes a self-contained MP4 clip with its source time range, stored and announced
     as a fan-out item on the topic `streaming-clips` as soon as it closes, while the
     upload continues. Import Streaming Clip Embeddings to make each clip searchable as
     it lands.
   - When the upload completes, it checks that the bytes it encoded are the completed
     object's. If a part was re-uploaded or left out, it encodes again from the object.
   - The full H.264/AAC MP4 is then registered as the viewing proxy (`proxy/viewing`).
     It replaces the MediaConvert proxy job of Default Video Pipeline.
2. **Wait for Ingest** passes at once (the upload is complete by then).
3. As in Default Video Pipeline: full media info, frames (MediaConvert), scrub track,
   poster, audio proxy and technical metadata.

## Gotchas

- An aborted upload fails the run at Streaming Transcode.
- The encode runs on ECS Fargate (8 vCPU). If uploads arrive faster than it encodes, the
  proxy is ready when the encoder catches up rather than right after the upload.
- Sources larger than the spool limit (150 GB by default) are not streamed; the step
  fails rather than filling the task's disk.
- Clips are pipeline data, not asset representations yet.
