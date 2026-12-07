# MediaConvert Submit

Submits an AWS MediaConvert transcoding job built from a structured outputs[] ladder (proxy videos, frame sequences, and/or audio-only stems per run), outputs a standardized job handle, and on the completion leg registers one Representation per rendition. The audio_stem output kind is an audio-only rendition produced alongside the video outputs. Every video and frame-capture output is deinterlaced (VideoPreprocessors.Deinterlacer, Control=NORMAL so progressive sources pass through untouched), so an interlaced source (MXF/XDCAM/HDV/DV) gives clean proxies and frame grabs rather than comb artifacts, and H.264 is encoded at CodecProfile HIGH (universally supported, ~10% more efficient than MAIN at equal quality). Note that MediaConvert conforms every output of a job to the job's video timeline when the input carries a video track — audio that outlives the video is truncated in ALL outputs of the job, including audio-only ones. To preserve full-length audio from such sources, extract it outside MediaConvert (ffmpeg audio-proxy node).

## Rendering a stored crop plan

`reframe.crop_plan_ref: {"aspect_ratio": "9x16", "version": 4}` renders version 4 of the
`reframe.crop.9x16` lane. The node reads that exact version through the Asset Service, so a
draft saved after launch changes nothing, and replaces the ratio list and framing with it.

- An all-Inference plan (every span `cropSource: inference`) renders with `smart_crop`, which
  follows the subject within a shot. Set `smart_crop_when_unedited: false` to render its boxes.
- Any span set or moved by a person renders the boxes as drawn (the multi-span render below).
- A JSON string is accepted, so a trigger form's `json` field can carry the reference.
- A missing version, or a span without a box, fails permanently naming the lane and version; a
  failed read is transient.

## Multi-span crop plans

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

## Custom aspect ratios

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

## Social reframing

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
