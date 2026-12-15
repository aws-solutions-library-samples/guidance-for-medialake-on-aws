# Extract Frames

`extract-frames` · latest **1.0.0** · runs as `lambda`

> Extracts a uniform frame grid from a video at a SUB-SECOND interval using ffmpeg, which the managed path cannot do: 'mediaconvert-submit.frame_interval_seconds' is an integer with a minimum of 1, so…

Extracts a uniform frame grid from a video at a SUB-SECOND interval using ffmpeg, which the managed path cannot do: 'mediaconvert-submit.frame_interval_seconds' is an integer with a minimum of 1, so it floors at 1 fps while every shot-detection threshold was calibrated at 4 fps (0.25 s apart). A sparser grid does not fail — it over-cuts, applying a threshold measured on a quarter of the content change per pair, silently. This node is what makes the calibrated grid reachable and 'shot-plan.acknowledgeUncalibratedGrid' unnecessary. Extraction is windowed in 60-second spans, uploading and deleting each window before the next, so peak /tmp is one window regardless of asset length; the remaining ceiling is the function TIMEOUT and it is refused up front rather than discovered at minute fourteen. Frame ordinals are GLOBAL and offset by 'firstFrameIndex', so a windowed fan-out over map-items produces one continuous sequence rather than several restarting at 1.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `source` |  | The upstream that says where the video is. 'mediaconvert-proxy-finalize' emits 'output_location'; a trigger or any node carrying an s3:// uri also works. Extraction reads the VIEWING PROXY rather than the original — §4 is explicit that shot detection runs on the H.264 proxy, and decoding an MXF original would spend the whole budget on bytes the algorithm never looks at. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `frames` |  | Carries 'frames_prefix' (what shot-plan lists), 'extracted_fps' (what shot-plan takes as sourceFps — the rate the frames REPRESENT, not the video's), the frame count, the global ordinal range, and 'grid_is_calibrated' so the run itself answers whether the boundaries downstream are trustworthy. |
| `failure` |  | Emitted when no source can be resolved, the span exceeds the per-invocation frame cap, ffmpeg cannot decode the source, or a decodable source yields no frames at all. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `sourceUri` | Source Video URI | `text` | config | `` |  | s3:// URI of the video to extract from. Leave empty to take it from the wired upstream ('output_location', 's3_uri' or 'uri'). Point this at a viewing proxy, not an original. |
| `assetId` | Asset ID | `text` | config | `` |  | The asset these frames belong to. Required rather than optional: the output prefix is scoped by asset, and writing a grid where another asset's frames live would make a shot lane describe the wrong video. |
| `fps` | Frames Per Second | `number` | config | `4` |  | Frames extracted per second of content. Defaults to 4 — taken from the algorithm's own COARSE_FPS constant rather than written here twice, so the extraction rate and the rate the thresholds were measured at cannot drift apart. Lowering it saves time and money and DE-CALIBRATES the detector, which over-cuts without error; the node warns and reports 'grid_is_calibrated: false' rather than refusing, because a coarse grid is still useful for a rough pass. Under a 'frame-extract-plan' fan-out the planned window's rate is used instead, so the frames always match the rate the plan publishes to its consumers. |
| `startSeconds` | Start (seconds) | `number` | config | `0` |  | Where in the video to begin. Used with 'durationSeconds' and 'firstFrameIndex' to fan a long asset out over map-items. Under a 'frame-extract-plan' fan-out the planned window's start is used instead. |
| `durationSeconds` | Duration (seconds) | `number` | config | `` |  | How much content to extract. Empty means to the end, probed from the video itself; when the probe reports nothing the node refuses rather than guessing, because a guessed duration either truncates the asset or spends the whole timeout decoding past its end. |
| `firstFrameIndex` | First Frame Index | `number (integer)` | config | `0` |  | Ordinal offset for this window's frames. THE field that makes a fan-out work: without it every window restarts at frame 1 and the second window overwrites the first. Set it to the running total of frames already extracted. Under a 'frame-extract-plan' fan-out the planned window's ordinal block is used instead. |
| `outputPrefix` | Output Prefix (override) | `text` | config | `` |  | Where the frames land, relative to the run's data bucket. Defaults to a per-asset path under the execution prefix, which is what makes the grid expire with the run rather than accumulating. |
| `jpegQuality` | JPEG Quality | `number (integer)` | config | `3` |  | ffmpeg mjpeg quality, 2 (best) to 31 (worst). Defaults to 3: indistinguishable from 2 to a whole-frame embedding while saving about a fifth of the bytes on every frame. Do not raise it far — compression artefacts are exactly the high-frequency change a cosine distance between consecutive frames reads as content moving. |
| `maxWidth` | Max Width | `number (integer)` | config | `0` |  | Longest output width in pixels; 0 keeps the source. Downscale only. A vision model prices an image by its DIMENSIONS, so this — not jpegQuality — is what lowers its bill. |
| `maxFrames` | Frame Cap | `number (integer)` | config | `30000` |  | Refuses a span yielding more frames than this before any decoding starts. Defaults to 30,000 (just over two hours at 4 fps). A TIME guard, not a disk one — windowing bounds disk — and failing up front beats a half-populated prefix that shot-plan would read as a complete asset. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Extracts a uniform frame grid from a video at a SUB-SECOND interval using |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
