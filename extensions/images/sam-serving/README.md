# Segment Anything Serving

The serving image of the `sam-async` profile: Meta's Segment Anything models through
transformers on a SageMaker async GPU endpoint (`ml.g5.xlarge` by default). AWS's PyTorch
inference DLC, pinned by digest, with a hash-locked transformers stack and an entrypoint that
verifies the staged bundle against `MEDIALAKE_BUNDLE_DIGEST` before loading anything. It
segments still images only; video tracking is not served.

The staged checkpoint's `model_type` picks the family:

| Family | Checkpoints | Prompts | What comes back |
|---|---|---|---|
| SAM 2 | `sam2`, `sam2_video` (for example `facebook/sam2.1-hiera-large`) | positive boxes, points, or none | one mask per box (points refine one box or mark one object); with no prompt, every object in the image |
| SAM 3 | `sam3`, `sam3_video` (`facebook/sam3`) | a text phrase, positive and negative boxes, or both | every instance of the concept |

A prompt the family cannot take (text for SAM 2, points for SAM 3) is refused with 422.

## Contract

SageMaker async calls `/invocations` with `image.segment-request.v1`:

```json
{
  "schema": "image.segment-request.v1",
  "jobId": "…",
  "input": {
    "imageUri": "s3://<bucket>/<async-input prefix>/source.png",
    "boxes": [{"x": 10, "y": 20, "width": 100, "height": 80}],
    "points": [{"x": 50, "y": 40, "label": "positive"}],
    "text": "dog"
  },
  "options": {"threshold": 0.5, "maskThreshold": 0.5, "maxInstances": 50},
  "output": {"resultPrefix": "s3://<bucket>/<result prefix>/"}
}
```

`threshold` is SAM 3's score cut-off, or SAM 2's predicted-IoU cut-off when it segments
everything (default 0.88). Each instance's mask is a 1-bit PNG at the source size under
`<resultPrefix>/masks/<n>.png`, and `<resultPrefix>/result.json` (`image.segment-result.v1`)
lists the instances (by score, or in box order for box prompts) with their box in source pixels,
the mask's URI, area and SHA-256, the family and mode, and `computeSeconds`: the model's own
time, which the job is priced on at the instance's hourly rate. The worker's contract adapter
(`backend/src/models/infra/profiles/sam-async.ts`) validates that file as untrusted before
reading any mask.

## What it trusts

Only the verified bundle. The model directory may hold no Python or pickle files (the
repositories' `.pt` checkpoints are never staged), `config.json` must name an allowlisted
`model_type` and architecture and no `auto_map`, and the Hub is offline for the whole process.
Meta's own `sam2` and `sam3` packages are not installed.
