# Source Media Info

Extracts technical media info (container, video/audio/text tracks, codecs, resolution, frame rate, duration, bit rate) from the original/source asset using MediaInfo (WASM). Reads only the byte ranges MediaInfo needs from S3 (container header, plus the trailer when required) instead of downloading the whole file.

## Uploads still in progress (1.1.0)

From 1.1.0 (working from 1.1.1, which declares the constraint the platform needs to hand it a `receiving` asset) the node also probes an asset whose upload has not finished: a multipart upload
whose first part registered the asset (S3 connector 3.8.0 with `partIngest`, started by
**Object Ingest Started**). Its location is `receiving` and the object does not exist yet,
so the node reads the upload's first part with S3 GetPart instead.

- The output carries `partial_object: true`, `technical.upload_id` and
  `technical.available_bytes` (the first part's size). MediaInfo saw only that part, so
  file size, duration and bit rate may be estimates or missing; a container whose index
  sits at the end (non-fast-start MP4) may report little.
- A partial result is never written back to the asset and never promotes the source
  representation. Probe again after **Wait for Ingest** for the authoritative result.
- The pipeline's role needs `s3:GetIncompleteUpload` on the source bucket (granted by
  the platform).
