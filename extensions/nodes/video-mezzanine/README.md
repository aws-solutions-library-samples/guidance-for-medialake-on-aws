# Video Mezzanine (ProRes)

Transcodes a video that MediaConvert cannot read to an Apple ProRes `.mov` with 24-bit PCM audio, so the rest of a video pipeline (viewing proxy, frame grabs, scrub track) can run on it. ffmpeg's `prores_ks` encoder reads the source as a stream from S3, so its size is not bounded by local storage; only the mezzanine is written to the task's disk.

MediaConvert refuses these sources (job errors 1020, 1030 and 1040, measured on a dev deployment), and ffmpeg decodes all of them:

| Codec | MediaInfo codec id |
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

The node transcodes whatever it is given; the Default Video Pipeline sends it only the sources above, with a `conditional-branch` on `video.codec_id`, `video.format_profile`, the first audio track's codec id and `general.format`.

The mezzanine is a working copy in the step folder of the pipeline data bucket, tagged to expire after two days. Copy it to the managed plane with `s3-copy` and register it with `representation-register` as `master/mezzanine`.

The default is ProRes 422: about 147 Mb/s at 1080p, roughly 66 GB an hour, which is ample for a 1080p viewing proxy and frame grabs. 422 HQ (about 220 Mb/s, 99 GB an hour) suits a master people will edit. The task has 200 GB of ephemeral storage, so the longest 1080p source is about three hours at 422 and two at 422 HQ; choose 422 LT, or set `max_width`, for longer sources.
