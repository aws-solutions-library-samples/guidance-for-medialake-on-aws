# Smart Crop Analyze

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

## Limits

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
