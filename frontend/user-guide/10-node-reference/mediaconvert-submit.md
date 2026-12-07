# MediaConvert Submit

`mediaconvert-submit` · latest **1.0.0** · runs as `lambda`

> Submits a MediaConvert job from an outputs[] ladder (proxy videos, frame sequences, audio stems, reframed social renditions), returns a job handle, and finalizes the outputs on completion.

Submits an AWS MediaConvert transcoding job built from a structured outputs[] ladder (proxy videos, frame sequences, and/or audio-only stems per run), outputs a standardized job handle, and on the completion leg registers one Representation per rendition. The audio_stem output kind is an audio-only rendition produced alongside the video outputs. Every video and frame-capture output is deinterlaced (VideoPreprocessors.Deinterlacer, Control=NORMAL so progressive sources pass through untouched), so an interlaced source (MXF/XDCAM/HDV/DV) gives clean proxies and frame grabs rather than comb artifacts, and H.264 is encoded at CodecProfile HIGH (universally supported, ~10% more efficient than MAIN at equal quality). Note that MediaConvert conforms every output of a job to the job's video timeline when the input carries a video track — audio that outlives the video is truncated in ALL outputs of the job, including audio-only ones. To preserve full-length audio from such sources, extract it outside MediaConvert (ffmpeg audio-proxy node).

### Rendering a stored crop plan

`reframe.crop_plan_ref: {"aspect_ratio": "9x16", "version": 4}` renders version 4 of the
`reframe.crop.9x16` lane. The node reads that exact version through the Asset Service, so a
draft saved after launch changes nothing, and replaces the ratio list and framing with it.

- An all-Inference plan (every span `cropSource: inference`) renders with `smart_crop`, which
  follows the subject within a shot. Set `smart_crop_when_unedited: false` to render its boxes.
- Any span set or moved by a person renders the boxes as drawn (the multi-span render below).
- A JSON string is accepted, so a trigger form's `json` field can carry the reference.
- A missing version, or a span without a box, fails permanently naming the lane and version; a
  failed read is transient.

### Multi-span crop plans

A `crop_plan` with several boxes renders in one job. Each box holds from its `t_ms`
(source time) until the next, so the spans tile the timeline with no gaps or overlaps:

```json
"framing": {
  "kind": "crop_plan",
  "source": "adjusted",
  "source_width": 1920, "source_height": 1080,
  "boxes": [
    {"t_ms": 0,    "x": 656,  "y": 0, "width": 608, "height": 1080},
    {"t_ms": 4200, "x": 1100, "y": 0, "width": 608, "height": 1080}
  ]
}
```

- **One input, overlays for the rest.** The input's `Crop` is the first span; every later
  span is a video overlay of the same file, clipped to the span and cropped to its box. The
  audio is the base input's, untouched. (One input per span was measured to drop 12–16 ms of
  audio at every join.) Up to 100 spans: MediaConvert allows 99 overlays.
- **Frame-exact.** Boundaries are snapped to whole frames once, at the source frame rate
  (NTSC rates use the actual rate), so no frame is repeated or dropped.
- **Runs alone.** The input crop and overlays apply to every output, so a multi-span plan must be the
  run's only output; render other ratios in another run. It runs without accelerated
  transcoding.
- **Checks before submit:** every box has the ratio and fits the source; a plan carrying
  `source_width`/`source_height` is refused on a source of another size; the source
  dimensions and frame rate must be known.
- A segment subject clips the plan to its window. A one-box plan renders as a static crop.

### Custom aspect ratios

The catalog below stays as the preset list. A custom `W:H` is accepted wherever a ratio is:
a `reframed_video` output's `aspect_ratio`, a crop plan's `aspect_ratio`, and
`reframe.custom_aspect_ratios` (a list, or one comma-separated string from a trigger form's
text field: `"5:7, 21:9"`).

- **One key per shape.** `normalize_ratio_key` reduces to lowest terms and writes `WxH`
  (`10:14` → `5x7`); a ratio equal to a preset becomes the preset key (`18:32` → `9x16`,
  `191:100` → `1.91x1`). Presets and custom entries are merged and de-duplicated, so two
  spellings never make two renditions.
- **Bounds.** Whole numbers 1–100, between 1:3 and 3:1.
- **Size.** The short side is the resolution class (720 or 1080) and the long side is
  rounded down to even: 5:7 at 1080 is 1080×1512, 21:9 (`7x3`) is 2520×1080. `source` fits
  the source without upscaling.
- **Smart crop** still needs width ≤ height; a landscape custom ratio is refused before a
  job is submitted.
- `reframe.aspect_ratios` may be empty when custom ratios are given. At least one ratio is
  needed in total, and presets plus custom ratios share the 10-output cap.

```json
"reframe": {
  "aspect_ratios": "{{nodes.manual_trigger.output.params.aspect_ratios}}",
  "custom_aspect_ratios": "{{nodes.manual_trigger.output.params.custom_aspect_ratios ?? \"\"}}"
}
```

### Social reframing

A fourth output kind, `reframed_video`, produces a rendition at another aspect ratio. The
catalog (`src/reframe.py`) carries the standard social shapes and the platforms that use them:

| Key | Size (1080 class) | Platforms |
|---|---|---|
| `9x16` | 1080×1920 | TikTok, Instagram Reels / Stories, YouTube Shorts, Facebook Reels, Snapchat Spotlight, Pinterest video |
| `4x5` | 1080×1350 | Instagram / Facebook feed, LinkedIn mobile, Threads |
| `3x4` | 1080×1440 | Instagram grid |
| `1x1` | 1080×1080 | Instagram, Facebook, LinkedIn, X feeds |
| `2x3` | 1080×1620 | Pinterest pins |
| `16x9` | 1920×1080 | YouTube, X, LinkedIn, Facebook, web |
| `1.91x1` | 1200×628 | Link previews, landscape ads |

`framing` decides how the source picture is fitted into the new shape:

- `center_crop` — fill the frame and cut the overflow evenly (MediaConvert `FILL`). Looks native; can cut people at the edges of a wide shot.
- `anchored_crop` (`{kind, anchor: left|right|top|bottom}`) — fill the frame but keep one edge; an explicit `Crop` computed from the source dimensions, so run `source-media-info` first.
- `letterbox` — keep the whole picture, pad black (`FIT`).
- `smart_crop` — Elemental Inference follows the region of interest (`SMART_CROP`). Vertical or square outputs only; available in us-east-1, us-west-2, eu-west-1, ap-south-1 and ap-southeast-2; billed as a Professional-tier output plus Inference; incompatible with accelerated transcoding (the node turns acceleration off for such jobs and refuses `acceleration_mode: ENABLED`). The MediaConvert queue must allow concurrent feeds; the deployment's queue is named through `MEDIACONVERT_QUEUE_ARN`.
- `crop_plan` (`{kind, source: inference|manual, boxes: [{t_ms, x, y, width, height}]}`) — reserved for crop boxes produced by Elemental Inference and reviewed, or drawn by hand. One box renders as a static crop; several render as a multi-span plan (above).

The `reframe` block expands to one `reframed_video` per selected ratio and every field accepts a `{{…}}` reference, so a manual trigger form can drive it:

```json
"reframe": {
  "aspect_ratios": "{{nodes.manual_trigger.output.params.aspect_ratios ?? [\"9x16\"]}}",
  "framing": "{{nodes.manual_trigger.output.params.framing ?? \"center_crop\"}}",
  "resolution": "{{nodes.manual_trigger.output.params.resolution ?? \"1080\"}}"
}
```

Reframed renditions are **not registered by this node**. The completion leg returns them under
`outputs[]` (URI, ratio, size, framing, crop, codec); wire that into `register-renditions`, which
copies the bytes to durable storage and registers them as `proxy/reframe` representations of the
parent asset or as derived assets. `proxy_video`, `frame_sequence` and `audio_stem` are
registered by this node's completion leg.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `source` |  | Source video to transcode |
| `completion` |  | Terminal completion payload from wait-for-async-job (drives per-output Representation registration) |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `job_handle` |  | Job handle for wait-for-async-job |
| `representations` |  | Completion leg: Representations registered for proxy/frame/stem outputs, plus the structured reframed outputs[] for register-renditions |
| `failure` |  | Emitted on submission failure |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `input` | Input | `group` | config | `{"source_mode": "upstream", "asset_rendition": "source/origi…` |  | How to resolve the source video for the transcode job |
| &nbsp;&nbsp;`source_mode` | Source Mode | `select` | config | `upstream` |  | How to resolve the source video: from upstream node output or from the asset service |
| &nbsp;&nbsp;`asset_rendition` | Asset Rendition | `text` | config | `source/original` |  | Rendition type to resolve from the asset service when source_mode is asset_service |
| &nbsp;&nbsp;`pad_video` | Pad Video to Audio Duration | `boolean` | config | `false` |  | Synthesize black video frames (MediaConvert PadVideo=BLACK) so the video track matches the audio duration. Every output of a job is conformed to the video timeline, so without this a source whose audio outlives its video is truncated at the video end in ALL outputs; with it, the complete program is preserved. No effect when the tracks already align. CONSTRAINT: MediaConvert requires every output group of a padded job to carry an audio output, so pad_video cannot be combined with a frame_sequence output in the same job — put frame captures in a separate unpadded mediaconvert-submit node. |
| &nbsp;&nbsp;`clip_to_subject_segment` | Clip to Subject Segment | `boolean` | config | `false` |  | When the run's subject is an asset segment with a time window, cut the input to that window (MediaConvert InputClippings) so every output contains only the segment. A whole-asset subject is transcoded whole; a page or region segment is refused. |
| &nbsp;&nbsp;`clip_frame_rate` | Clip Frame Rate | `number` | config |  |  | Frames per second used to express the segment window as a timecode. Leave empty to read it from the source's recorded MediaInfo. |
| `outputs` | Output Ladder | `group` | config | `[{"kind": "proxy_video", "name": "proxy", "codec": "H264", "…` |  | Structured transcode output ladder: 0-10 outputs, each a proxy_video rendition, a frame_sequence, an audio_stem, or a reframed_video (another aspect ratio). Reframed outputs can also come from the Reframe block. The face chip strip summarizes the ladder (output count + top rung). |
| &nbsp;&nbsp;`kind` | Output Kind | `select` | config | `proxy_video` |  | Kind of output: a proxy video rendition or an extracted frame sequence |
| &nbsp;&nbsp;`name` | Output Name | `text` | config | `` |  | Logical name for this output (used to derive the name modifier when name_modifier is not set) |
| &nbsp;&nbsp;`aspect_ratio` | Aspect Ratio | `select` | config | `9x16` |  | Target aspect ratio for a reframed_video output: a preset, or a custom W:H such as 5:7 (whole numbers 1-100, between 1:3 and 3:1). |
| &nbsp;&nbsp;`framing` | Framing | `select` | config | `center_crop` |  | How the source picture is fitted into the new shape: center_crop fills the frame and cuts the overflow evenly; letterbox fits the whole picture with black bars; smart_crop lets Elemental Inference follow the region of interest (vertical/square outputs, five regions, disables accelerated transcoding). Objects {kind: anchored_crop, anchor} and {kind: crop_plan, boxes} are accepted for anchored and planned crops; a crop_plan with several boxes (each holding from its t_ms until the next) renders in one job (input crop plus video overlays, up to 100 spans) and must be the run's only output. |
| &nbsp;&nbsp;`resolution` | Resolution | `select` | config | `1080` |  | Pixel size class for a reframed_video output: 720 or 1080 on the short side, or 'source' for the largest size that fits the source without upscaling. |
| &nbsp;&nbsp;`codec` | Video Codec | `select` | config | `H264` |  | Video codec for a proxy_video output |
| &nbsp;&nbsp;`rate_control` | Rate Control | `select` | config | `QVBR` |  | Rate control mode for a proxy_video output |
| &nbsp;&nbsp;`quality_level` | Quality Level | `slider` | config | `7` |  | QVBR quality level for a proxy_video output (1-10, higher is better) |
| &nbsp;&nbsp;`max_height` | Max Height | `number` | config | `720` |  | Maximum output video height in pixels for a proxy_video output |
| &nbsp;&nbsp;`max_bitrate_kbps` | Max Bitrate (kbps) | `number` | config | `2500` |  | Maximum video bitrate in kilobits per second for a proxy_video output |
| &nbsp;&nbsp;`container` | Container | `select` | config | `MP4` |  | Container format for a proxy_video output |
| &nbsp;&nbsp;`audio_codec` | Audio Codec | `select` | config | `AAC` |  | Audio codec for a proxy_video or audio_stem output. audio_stem outputs support AAC (MP4 container) and MP3 (raw) only. |
| &nbsp;&nbsp;`audio_bitrate_kbps` | Audio Bitrate (kbps) | `number` | config | `128` |  | Audio bitrate in kilobits per second for a proxy_video or audio_stem output |
| &nbsp;&nbsp;`audio_channels` | Audio Channels | `number` | config | `2` |  | Number of audio channels for a proxy_video or audio_stem output |
| &nbsp;&nbsp;`audio_sample_rate` | Audio Sample Rate (Hz) | `number` | config | `48000` |  | Audio sample rate in Hz for a proxy_video or audio_stem output |
| &nbsp;&nbsp;`format` | Frame Format | `select` | config | `JPEG` |  | Image format for a frame_sequence output |
| &nbsp;&nbsp;`interval_seconds` | Frame Interval (seconds) | `number` | config | `1` |  | Interval between extracted frames in seconds for a frame_sequence output |
| &nbsp;&nbsp;`width` | Frame Width | `number` | config | `320` |  | Width of extracted frame images in pixels for a frame_sequence output |
| &nbsp;&nbsp;`name_modifier` | Name Modifier | `text` | config | `` |  | MediaConvert NameModifier appended to the output file name. Derived from the output name when empty. |
| `reframe` | Reframe (social ratios) | `group` | config |  |  | Produce one reframed rendition per selected aspect ratio with one framing and one encode template. Every field accepts a {{...}} reference, so a manual trigger form can drive the ratio list, framing and resolution. Leave empty to produce no reframed outputs. |
| &nbsp;&nbsp;`aspect_ratios` | Aspect Ratios | `multiselect` | config | `["9x16"]` |  | Preset social aspect ratios to produce, one rendition each. Combine with Custom Aspect Ratios; at least one ratio is needed in total. |
| &nbsp;&nbsp;`custom_aspect_ratios` | Custom Aspect Ratios | `text` | config | `` |  | Custom ratios as W:H, separated by commas (for example 5:7, 21:9). Whole numbers 1-100, between 1:3 and 3:1. A ratio equal to a preset uses the preset. Smart crop needs width <= height. |
| &nbsp;&nbsp;`framing` | Framing | `select` | config | `center_crop` |  | How the source picture is fitted into the new shape: center_crop fills the frame and cuts the overflow evenly; letterbox fits the whole picture with black bars; smart_crop lets Elemental Inference follow the region of interest (vertical/square outputs, five regions, disables accelerated transcoding). Objects {kind: anchored_crop, anchor} and {kind: crop_plan, boxes} are accepted for anchored and planned crops; a crop_plan with several boxes (each holding from its t_ms until the next) renders in one job (input crop plus video overlays, up to 100 spans) and must be the run's only output. |
| &nbsp;&nbsp;`resolution` | Resolution | `select` | config | `1080` |  | 720 or 1080 on the short side, or 'source' for the largest size that fits the source without upscaling (needs source-media-info upstream). |
| &nbsp;&nbsp;`name_prefix` | Output Name Prefix | `text` | config | `social` |  | Logical name prefix; the ratio key is appended (social_9x16). |
| &nbsp;&nbsp;`template` | Encode Template | `group` | config | `{"codec": "H264", "rate_control": "QVBR", "quality_level": 8…` |  | Codec and audio settings shared by every reframed rendition. |
| &nbsp;&nbsp;&nbsp;&nbsp;`codec` | Video Codec | `select` | config | `H264` |  | Video codec for reframed renditions. |
| &nbsp;&nbsp;&nbsp;&nbsp;`rate_control` | Rate Control | `select` | config | `QVBR` |  | Rate control mode. |
| &nbsp;&nbsp;&nbsp;&nbsp;`quality_level` | Quality Level | `slider` | config | `8` |  | QVBR quality level (1-10). |
| &nbsp;&nbsp;&nbsp;&nbsp;`max_bitrate_kbps` | Max Bitrate (kbps) | `number` | config | `8000` |  | Maximum video bitrate. |
| &nbsp;&nbsp;&nbsp;&nbsp;`container` | Container | `select` | config | `MP4` |  | Container format. |
| &nbsp;&nbsp;&nbsp;&nbsp;`audio_codec` | Audio Codec | `select` | config | `AAC` |  | Audio codec. |
| &nbsp;&nbsp;&nbsp;&nbsp;`audio_bitrate_kbps` | Audio Bitrate (kbps) | `number` | config | `128` |  | Audio bitrate. |
| &nbsp;&nbsp;&nbsp;&nbsp;`audio_channels` | Audio Channels | `number` | config | `2` |  | Audio channel count. |
| &nbsp;&nbsp;&nbsp;&nbsp;`audio_sample_rate` | Audio Sample Rate (Hz) | `number` | config | `48000` |  | Audio sample rate. |
| &nbsp;&nbsp;`crop_plan_ref` | Crop Plan | `json` | config |  |  | Render a crop plan: {aspect_ratio, plan_name?, version} of its reframe.crop.<ratio>[.<name>] lane, or {aspect_ratio, plan_name?, spans} for the editor's unsaved plan. Replaces the ratio list and framing. An all-Inference plan renders with smart crop unless smart_crop_when_unedited is false. |
| `acceleration_mode` | Acceleration Mode | `select` | config | `PREFERRED` |  | MediaConvert hardware acceleration mode. Smart crop (Elemental Inference) cannot run accelerated: PREFERRED is downgraded to DISABLED for such jobs, ENABLED is refused. |
| `register_outputs` | Register Outputs | `boolean` | config | `true` |  | Register each output as a representation of the source asset (proxy/viewing, stem/audio, still/filmstrip). Turn off for derived files that are not renditions of the whole asset, such as segment clips; the completion output then lists the written files. reframed_video outputs are never registered by this node; the completion output lists them under outputs[] for the register-renditions node. |
| `dry_run` | Dry Run | `boolean` | config | `false` |  | Validate job settings without submitting to MediaConvert |
| `asset_id` | Asset Id | `text` | wired |  |  | The asset the renditions belong to, when it does not arrive on the upstream payload (asset_id/assetId) or the run's subject. A {{...}} reference. |
| `representation_id` | Source Representation Id | `text` | wired |  |  | The representation the renditions are derived from (lineage), when it does not arrive on the upstream payload. A {{...}} reference. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Submits a MediaConvert job from an outputs[] ladder (proxy videos, frame |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
