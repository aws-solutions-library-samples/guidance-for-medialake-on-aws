# Default Video Pipeline

Ingests any video asset from any connector (every MediaConvert-supported input container, including MXF), extracts media info, and produces an H.264 1080p viewing proxy and a 1 fps JPEG frame sequence via two MediaConvert jobs. The proxy is H.264 (mediaconvert-submit, QVBR quality 7 capped at 8000 kbps, CodecProfile HIGH) rather than H.265 so it plays in every browser on every operating system — H.265-in-MP4 does not decode in Firefox on any platform, nor in Chrome/Edge on Windows machines without a hardware HEVC path. Both MediaConvert jobs also deinterlace (VideoPreprocessors.Deinterlacer with Control=NORMAL, a no-op on progressive sources), so interlaced tape-era material — MXF/XDCAM/HDV/DV — does not yield comb-artifacted proxies or frame grabs. The transcode is split across two jobs: a padded proxy job (input.pad_video: black frames are synthesized so the proxy carries the complete program when the audio outlives the video track, keeping in-app playback full-length) and a separate unpadded frames job — MediaConvert requires every output group of a padded job to carry an audio output, which a frame-capture group cannot, so the two cannot share a job. The frames job also carries a throwaway 240p carrier rendition (MediaConvert rejects jobs whose only outputs are frame captures); the carrier is never copied or registered — and a full-length 128 kbps MP3 audio proxy via the ffmpeg audio-proxy node, registered as `proxy/audio` (`stem/audio` means one separated track, so the full mix is never registered under it). The audio proxy is extracted directly from the source original, so sources whose audio outlives their video track keep their complete audio for transcription and audio analysis — every output of a MediaConvert job (the muxed proxy, and even an audio-only output in the same job) is conformed to the job's video timeline and silently truncates that tail; the ffmpeg extraction has no such constraint. That extraction streams the original from S3 over a presigned HTTPS URL (audio-proxy) instead of staging it on ephemeral disk, so the audio proxy does not fail on assets whose original exceeds a 4 GB /tmp allowance — roughly an hour of 10 Mbps 1080p, or minutes of mezzanine — and it runs on ECS Fargate rather than Lambda, so it is not bounded by Lambda's 15-minute ceiling either. Measured on real content the node's time is dominated by READING the source (~21s per GiB) rather than by encoding, so it is large mezzanine masters, not long durations, that exhaust the Lambda budget. A WebVTT thumbnail track is generated from the frame sequence and registered together with the frames as a scrub_filmstrip representation for player scrub previews, and the frame 3 seconds in (generate-webvtt `poster_frame_seconds`; the last frame for a video shorter than that) is registered separately as a single-file thumbnail so the asset has a poster on the assets grid and in the detail player. MediaInfo technical metadata is written as representation-level EMBEDDED metadata (an explicit update-asset-metadata node targets the source_original representation with the 'mediainfo' embedded standard), surfaced in the asset detail Embedded tab — never as an asset-level namespace. Every representation this graph registers also records its size in bytes (representation-register): the viewing proxy takes the size s3-copy already measured while listing the copied prefix, and the audio proxy takes the one ffmpeg already reported, so neither costs an extra AWS call, and an asset's total storage can be summed.

## Sources MediaConvert cannot read

Some sources MediaConvert refuses (job errors 1020, 1030, 1040). After **Media Info**, the
**Needs a Mezzanine?** branch matches them by `video.codec_id`, `video.format_profile`,
the first audio track's codec id and `general.format`:

| Codec | Codec id |
|---|---|
| FFV1 | `V_FFV1` (MKV), `FFV1` (AVI, MOV) |
| FFVHuff | `FFVH` |
| UT Video | `ULY0`, `ULY2`, `ULRG`, … |
| MagicYUV | `M8Y0`, `M8RA`, … |
| Snow | `SNOW` |
| ZMBV (DOSBox capture) | `ZMBV` |
| ProRes in Matroska | `V_PRORES` |
| 10-bit RGB uncompressed | `r210` |
| Dirac / VC-2 | `drac`, `V_DIRAC` |
| HAP | `Hap1`, `Hap5`, `HapY`, … |
| H.266 / VVC | `vvc1`, `vvi1`, `V_MPEGI/ISO/VVC` |
| H.263+ in MOV | `H263` |
| H.264 High 4:4:4 Predictive (incl. lossless) | by `video.format_profile` |
| RealVideo 1–4 | `RV10`–`RV40`, `V_REAL/RV40`, … |
| Dolby TrueHD audio | `A_TRUEHD`, `mlpa` (first audio track) |
| NUT or RealMedia container | `Nut`, `RealMedia` (by `general.format`) |

A match runs **ProRes Mezzanine (ffmpeg)** (`video-mezzanine`), which writes an Apple
ProRes 422 `.mov` with PCM audio. **Copy Mezzanine to Derived** and **Register
Mezzanine** record it on the asset as `master/mezzanine`. **Media Info (transcode
source)** then probes the mezzanine, and both MediaConvert jobs read it. Any other source
skips the branch: that second Media Info probes the original, and the jobs read the
original as before. The audio proxy and the technical metadata always come from the
original.

The list comes from running every candidate through this pipeline on a dev deployment.
MediaConvert read many codecs its published input list leaves out (DNxHR and CineForm in
MOV, HEVC, VP9 and AV1 in Matroska, Theora in Ogg, HuffYUV, Cinepak, Sorenson, WMV2), so
those stay on the direct path. H.264 High 4:4:4 Predictive is routed as a whole: MediaConvert refused the lossless
kind, and MediaInfo reports the same profile for lossy 4:4:4, which it read. HAP and VVC
ids beyond the tested `Hap1` and `vvc1` are routed with them. To route another codec,
add its id to the branch's rule.

## Starting on the first part of an upload

The trigger selects **Object Ingest Started** and **Object Ingested**. With a
connector that ingests from the first part of a multipart upload (an S3 connector with
`partIngest`), the run starts as soon as part 1 lands:

1. **Media Info (first part)** probes the bytes that have arrived (Source Media Info
   reads the first part with S3 GetPart). Its result is marked `partial_object` and is not
   written to the asset.
2. **Wait for Ingest** pauses the run until the connector reports **Object Ingest
   Completed**, and fails it if the upload is aborted.
3. The rest of the graph runs on the complete object, as before, starting with a full
   **Media Info**.

Any other upload starts on Object Ingested and passes the wait at once. The Object
Ingested event that completes an already-started upload does not start a second run.
