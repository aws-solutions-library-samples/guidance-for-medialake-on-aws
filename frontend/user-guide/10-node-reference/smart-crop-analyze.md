# Smart Crop Analyze

`smart-crop-analyze` · latest **1.0.0** · runs as `lambda`

> Runs Elemental Inference smart crop on a video through one small MediaConvert job and returns draft crop plans per ratio for update-asset-metadata to propose to reframe.crop.<ratio>.

Turns Elemental Inference's smart-crop choices into **draft crop plans** a person can review,
adjust and approve in Reframe mode before rendering.

MediaConvert's Smart crop renders a cropped video but returns no crop data. This node runs one
small `SMART_CROP` analysis job and reads the region-of-interest centres from the
MediaConvert-managed Elemental Inference feed while the job runs (windows of 30 s or less, until
the centres cover the range and two reads agree). It then derives, per ratio, the items of a
draft for `reframe.crop.<ratio>` and returns them under `lanes.<key>`; the pipeline's
`update-asset-metadata` steps propose them as candidate versions (metadata writes belong to that
node, so every write shows in the pipeline):

- **Spans** follow the asset's `video.shots` lane when it has one; otherwise 2 s windows are
  merged while their centres stay within 4% of the frame.
- **Boxes** are the largest box of the ratio inside the frame, centred on the span's median
  centre (a median ignores a centre that briefly jumps to a passing object), clamped to the frame.
- Each span is marked `cropSource: inference` with a confidence that falls as the centres
  spread within it. An approved, unedited inference plan renders with MediaConvert's own smart
  crop (which follows the subject within a shot); once a person moves a box it renders the boxes.

### Limits

- One analysis job for all requested ratios: the centres do not depend on the output shape.
- The five vertical and square presets only (smart crop's limit, and a pipeline's write targets
  are fixed when it is saved); draft custom ratios in Reframe mode. `us-east-1`, `us-west-2`,
  `eu-west-1`, `ap-south-1`, `ap-southeast-2`.
- The track is read within one run (up to 15 minutes), so ranges longer than 10 minutes are
  refused: analyse a moment of a long video.
- If the job ends before the track is read, it retries once with a slower job (a second,
  full-height output). Reading a MediaConvert-managed feed is not documented by AWS; a failure
  is reported with its cause.
- Needs `source-media-info` upstream (size, frame rate, duration).

## Inputs

| Handle | Types | Description |
|---|---|---|
| `source` *(required)* |  | source-media-info output for the video: source_uri plus the width, height, frame rate and duration this node needs. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `drafts` |  | Draft crop plans: write-ready items per ratio under lanes.<key>, for update-asset-metadata. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `aspect_ratios` | Aspect Ratios | `multiselect` | config | `["9x16"]` |  | Preset ratios to draft crop plans for. Smart crop supports vertical and square ratios; draft custom ratios in Reframe mode. |
| `use_shots` | Follow Shots | `boolean` | config | `true` |  | Make one span per shot when the asset has a video.shots lane; otherwise group runs of similar framing. |
| `window_seconds` | Window (seconds) | `number` | config | `2` |  | Without shots: the window length that similar windows are merged from. |
| `clip_to_subject_segment` | Analyse Only the Moment | `boolean` | config | `true` |  | When the run's subject is a moment of the video, analyse only that range. |
| `max_duration_seconds` | Longest Range (seconds) | `number` | config | `600` |  | The track is read within one run, so longer ranges are refused. Analyse a moment of a long video instead. |
| `asset_id` | Asset ID | `text` | config |  |  | The asset to save the drafts on. Defaults to the upstream asset_id or the run's subject. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Runs Elemental Inference smart crop on a video through one small MediaConvert |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
